const weightFields = [
  ["price", "Price"], ["delivery", "Delivery history"],
  ["quality", "Quality history"], ["payment_terms", "Payment terms"],
];
const methods = { total_cost: "Lowest total cost", weighted: "Highest weighted score" };
const config = "#/configuration/buying-rules";
const esc = (value) => escapeHtml(value ?? "");
const money = (value) => value == null ? "—" : UI.money(value, true);
const words = (value) => UI.documentText(value || "");
const risk = (html) => `<span class="rfq-compare-risk">${html}</span>`;
const selectionReads = new WeakMap();

function offerEvidence(line, offer) {
  return `<div data-offer-evidence data-line="${esc(line.rfq_line_no)}" data-quote="${esc(offer.quote_no)}"></div>`;
}

function standardCostSlot(entries) {
  const keys = entries.map(({ line, offer }) => [line.rfq_line_no, offer.quote_no, line.qty]);
  return `<span data-standard-cost="${esc(JSON.stringify(keys))}">—</span>`;
}

function standardCostRow(entries) {
  const help = "Standard cost comes from the item master. The comparison covers the quoted or allocated quantities before freight and tax.";
  return `<dl class="facts facts-stack rfq-standard-cost"><div><dt title="${esc(help)}">Price vs standard cost${UI.tooltip(help)}</dt>
    <dd>${standardCostSlot(entries)}</dd></div></dl>`;
}

function selectionSummary(rfq) {
  const suppliers = [...this.comparisonSuppliers(rfq).values()].flatMap(({ name, lines }) => {
    const recommended = lines.filter(({ line, offer }) => this.offerChoice(line, offer).best);
    if (!recommended.length) return [];
    const entry = recommended.find(({ fact, offer }) => (fact?.vendor_score ?? offer.vendor_score) != null);
    return [`<li><strong>${esc(name)}</strong> · Vendor score ${this.scoreValue(entry?.fact?.vendor_score ?? entry?.offer.vendor_score)}
      · Price vs standard cost ${standardCostSlot(recommended)}</li>`];
  });
  return `<section><h3>Vendor score and price vs standard</h3>
    <p>${esc(this.rankingRule(rfq.comparison).legend)}</p>${suppliers.length ? `<ul>${suppliers.join("")}</ul>` : ""}</section>`;
}

function standardCostFigure(keys, evidence) {
  let actual = 0n, standard = 0n, delta = 0n;
  for (const [line, quote, quantity] of keys) {
    const { ppv, ppv_qty: qty = quantity } = evidence[line]?.[quote] || {};
    if (!ppv) return "Standard cost unavailable";
    const units = fixed(qty ?? quantity, scorePlaces);
    const value = (price) => roundRatio(fixed(price, scorePlaces) * units, 10n ** BigInt(2 * scorePlaces - 2));
    actual += value(ppv.actual);
    standard += value(ppv.standard);
    delta += DashKit.paise(ppv.amount);
  }
  const rupees = (paise) => UI.money(RfqsView.comparisonCost(paise), paise % 100n !== 0n);
  const prices = `${rupees(actual)} vs ${rupees(standard)}`;
  if (!delta) return `${prices} · At standard`;
  const gap = delta < 0n ? -delta : delta;
  const pct = standard ? roundRatio(gap * 1000n, standard) : null;
  return `${prices} · ${rupees(gap)}${pct == null ? "" : ` (${pct / 10n}.${pct % 10n}%)`} ${delta > 0n ? "above" : "below"}`;
}

async function fillOfferEvidence(host, rfq) {
  const slots = [...host.querySelectorAll(":is([data-offer-evidence], [data-standard-cost]):not([data-filled])")];
  if (!slots.length) return;
  slots.forEach((slot) => { slot.dataset.filled = ""; });
  if (!selectionReads.has(rfq)) {
    // the server answers only buyers, approvers and contract owners; an auditor opening the page asks nothing
    const mayRead = Auth.can("rfq.create", "rfq.send", "po.approve", "contract.manage", "contract.activate");
    selectionReads.set(rfq, !mayRead ? Promise.resolve({}) : API.getJSON(`/api/rfqs/${encodeURIComponent(rfq.id)}/selection-explanation`).catch(() => ({})));
  }
  const evidence = await selectionReads.get(rfq);
  for (const slot of slots) {
    if (!slot.isConnected) continue;
    if (slot.dataset.standardCost) {
      slot.textContent = standardCostFigure(JSON.parse(slot.dataset.standardCost), evidence);
      continue;
    }
    const offer = evidence[slot.dataset.line]?.[slot.dataset.quote];
    if (!offer) continue;
    const why = offer.why.length > 0;
    const reasons = why ? offer.why : offer.why_not;
    if (!reasons.length) continue;
    slot.insertAdjacentHTML("beforeend", `<div class="rfq-selection-reasons${why ? "" : " rfq-compare-risk"}">
      <strong>${why ? "Why this supplier" : "Why not"}</strong><ul>${reasons.map((reason) =>
        `<li>${words(reason)}</li>`).join("")}</ul></div>`);
  }
}

// The service supplies Decimal score parts. Keep trial arithmetic and paise exact in the browser.
const scorePlaces = 28;
function fixed(value, places) {
  const match = String(value ?? "").match(/^(\d*)(?:\.(\d+))?(?:e([+-]?\d+))?$/i);
  if (!match || !(match[1] || match[2])) return 0n;
  const [, integer, fraction = "", exponent = "0"] = match;
  const shift = places - fraction.length + Number(exponent);
  const digits = BigInt(integer + fraction);
  if (shift > 60 || shift < -60) return 0n;
  return shift >= 0 ? digits * 10n ** BigInt(shift) : digits / 10n ** BigInt(-shift);
}

const roundRatio = (numerator, denominator) => (2n * numerator + denominator) / (2n * denominator);

function creditValue(offer, facts, annualRate) {
  if (facts.credit_days == null || !annualRate) return null;
  const denominator = 365n * 100n ** 2n * 10n ** 12n;
  const advance = fixed(facts.advance_pct, 6);
  const notAdvanced = advance < 100_000_000n ? 100_000_000n - advance : 0n;
  const interest = fixed(offer.landed, 2) * notAdvanced * fixed(annualRate, 6) * BigInt(facts.credit_days);
  return roundRatio(interest, denominator);
}

function trialLine(view, line, method, weights, withSplit, annualRate) {
  const trial = line.explanation?.trial;
  const weighted = method === "weighted";
  const total = weights.reduce((sum, entry) => sum + entry, 0n);
  const offers = line.offers.map((offer) => {
    const facts = trial?.offers?.[offer.quote_no] || {};
    const value = creditValue(offer, facts, annualRate);
    const contribution = weightFields.reduce((sum, [key], i) =>
      sum + weights[i] * fixed(facts.score_parts?.[key], scorePlaces), 0n);
    const tenths = weighted && total && offer.rank != null
      ? roundRatio(contribution * 1000n, total * 10n ** BigInt(scorePlaces)) : null;
    return { ...offer, ...facts, credit_value: value == null ? null : view.comparisonCost(value),
      score: tenths == null ? null : `${tenths / 10n}.${tenths % 10n}`, tenths };
  });
  const cheapest = line.offers.find((offer) => offer.supplier_code === line.cheapest);
  for (const offer of offers) {
    if (cheapest && offer.qty_offered == null) {
      const gap = fixed(offer.cost, 2) - fixed(cheapest.cost, 2);
      if (gap > 0n) offer.cost_premium = view.comparisonCost(gap);
    }
  }
  const split = withSplit ? line.split : null;
  if (!trial || line.supplier_allocation || split?.worthwhile) return { ...line, offers, split };
  const originalMethod = line.explanation.method;
  const unchangedWeights = !weighted || weightFields.every(([key], i) => fixed(trial.weights[key], 6) === weights[i]);
  if (method === originalMethod && unchangedWeights && withSplit) return { ...line, offers };
  const rankable = offers.filter((offer) => offer.compliant && offer.counts && offer.qty_offered == null);
  const priorities = [
    weighted ? (o) => -o.tenths : (o) => fixed(o.cost, 2),
    ...trial.tie_break.map((tie) => tie === "delivery"
      ? (o) => o.delivery_days ?? Number.MAX_SAFE_INTEGER : (o) => -fixed(o.vendor_score, 4)),
    (o) => o.supplier_code,
  ];
  rankable.sort((a, b) => {
    for (const priority of priorities) {
      const first = priority(a), second = priority(b);
      if (first !== second) return first < second ? -1 : 1;
    }
    return 0;
  });
  const best = rankable[0];
  const why = best ? (weighted ? `Highest trial score · ${best.score}/100` : `Lowest total cost · ${money(best.cost)}`)
    : !withSplit && line.split?.worthwhile ? "No qualifying single quote covers the whole quantity." : line.why;
  return { ...line, offers, split, why, recommended: best?.supplier_code || null };
}

function comparisonTable(view, rfq, line, weighted) {
  const supplierFacts = new Map(rfq.comparison.suppliers.map((supplier) => [supplier.code, supplier]));
  const checks = new Map((line.explanation?.offers || []).map((offer) => [offer.quote, offer]));
  const quote = (offer) => ({ ...supplierFacts.get(offer.supplier_code), ...offer });
  const details = (offer) => checks.get(offer.quote_no);
  const quotedTerms = (offer) => {
    const { payment_name: name, payment_terms_code: code } = quote(offer);
    if (name || code) return esc(name || Terms.payment(code));
    return Object.hasOwn(offer, "payment_terms_code") ? "Unquoted"
      : esc(details(offer)?.payment || "Unquoted");
  };
  const delivery = (offer) => {
    const relative = details(offer)?.delivery || (offer.delivery_days != null
      ? `In ${plural(offer.delivery_days, "day")}` : "Unquoted");
    const date = offer.delivery_date ? `${UI.date(offer.delivery_date)} · ` : "";
    const shown = date + esc(relative);
    return offer.late_by || offer.flags?.some((flag) => flag.startsWith("delivers ")) ? risk(shown) : shown;
  };
  const price = (offer) => money(offer.cost) + (offer.qty_offered != null ? " · full-line estimate" : "") + (offer.cost_premium > 0
    ? `<br>${risk(`${money(offer.cost_premium)} dearer than the lowest qualifying full quote`)}` : "");
  const companyTerms = rfq.payment_terms;
  const rows = [
    ["Total cost compared", price],
    ["Price vs standard cost", (offer) => standardCostSlot([{ line, offer }])],
    ["Total incl. GST", (offer) => money(offer.landed)],
    ["Unit price after discount", (offer) => money(offer.net_price)],
    ["Freight and packing share", (offer) => money(offer.charges)],
    ["GST", (offer) => money(offer.tax)],
    ["Quantity offered", (offer) => esc(UI.quantity(offer.qty_offered ?? line.qty, line.uom))],
    ["Delivery vs need-by", delivery],
    ["Delivery terms", (offer) => {
      const code = quote(offer).delivery_terms;
      const terms = esc(code ? Terms.delivery(code) : "Unquoted");
      return code && rfq.delivery_terms && code !== rfq.delivery_terms ? risk(`${terms} · differs from RFQ`) : terms;
    }],
    ["Payment terms", (offer) => {
      const terms = quotedTerms(offer);
      const code = quote(offer).payment_terms_code;
      return companyTerms && code && companyTerms !== code ? risk(`${terms} · differs from RFQ`) : terms;
    }],
    ["Cash value of credit", (offer) => money(offer.credit_value)],
    ["Warranty", (offer) => quote(offer).warranty_months == null ? "Unquoted" : plural(quote(offer).warranty_months, "month")],
    ["Valid until", (offer) => {
      const valid = quote(offer).valid_until ? UI.date(quote(offer).valid_until) : "Unquoted";
      return offer.flags?.some((flag) => flag.startsWith("expired")) ? risk(valid) : valid;
    }],
    ["Certificates and required documents", (offer) => {
      const documents = offer.document_checks || details(offer)?.checks?.filter(({ text }) => /document|certificate/i.test(text));
      return documents?.length ? documents.map(({ text, pass }) => pass ? esc(text) : risk(esc(text))).join("<br>") : "—";
    }],
    ["Vendor score", (offer) => {
      const score = offer.vendor_score ?? details(offer)?.vendor_score;
      return score == null ? "No score" : `${esc(formatQty(score))}/100`;
    }],
    ...(weighted ? [["Weighted score", (offer) => offer.score == null ? "—" : `${esc(offer.score)}/100`]] : []),
    ["Must-haves and risks", (offer) => {
      const flags = [...new Set([...(offer.flags || []), ...(!offer.counts ? [offer.why_not] : []), ...(offer.questions || [])])];
      return flags.filter(Boolean).map((flag) => risk(words(flag))).join("<br>") || "Meets must-haves";
    }],
    ["Company recommendation", (offer) => offerEvidence(line, offer)],
  ];
  const heads = line.offers.map((offer) => {
    const recommended = line.recommended === offer.supplier_code;
    const splitPart = line.split?.worthwhile && line.split.parts?.find((part) => part.supplier_code === offer.supplier_code);
    return `<th scope="col">${UI.nameAndCode(offer.supplier_name && offer.supplier_name !== offer.supplier_code ? offer.supplier_name : "Supplier", offer.supplier_code)}
      ${recommended ? UI.statusChip("Recommended", "approved") : splitPart ? UI.statusChip("Part of recommended split", "approved") : ""}
      <div>${view.sourceButton(offer.quote_no, offer.supplier_name, line.offers.length > 1)}</div></th>`;
  }).join("");
  return `<div class="rfq-compare-scroll" tabindex="0" role="region" aria-label="${esc(line.name)} offers">
    <table class="rfq-compare-table"><thead><tr><th scope="col">Aspect</th>${heads}</tr></thead>
    <tbody>${rows.map(([label, cell]) => `<tr><th scope="row">${label}</th>${
      line.offers.map((offer) => `<td>${cell(offer)}</td>`).join("")}</tr>`).join("")}</tbody></table>
  </div>`;
}

function costChart(line, weighted) {
  const value = (offer) => weighted ? offer.score : offer.cost;
  const figures = line.offers.filter((offer) => value(offer) != null);
  const maximum = weighted ? 100 : Math.max(1, ...figures.map((offer) => Number(value(offer))));
  if (!figures.length) return "";
  return `<figure class="rfq-compare-chart">
    <figcaption>${weighted ? "Weighted score out of 100" : "Total cost compared"}</figcaption>
    ${figures.map((offer) => `<div class="rfq-compare-bar">
      <span>${esc(offer.supplier_name)}</span>
      <meter min="0" max="${maximum}" value="${Number(value(offer))}" aria-hidden="true"></meter>
      <strong>${weighted ? esc(value(offer)) : money(value(offer))}</strong>
    </div>`).join("")}
  </figure>`;
}

function results(view, rfq, method) {
  const weighted = method === "weighted";
  return rfq.comparison.lines.map((line) => {
    const supplier = line.offers.find((offer) => offer.supplier_code === line.recommended)?.supplier_name;
    const headline = supplier ? `Recommended · ${esc(supplier)}`
      : line.split?.worthwhile ? "Recommended · Split the line" : "Recommendation";
    const split = line.split ? `<p class="rfq-compare-split"><strong>Split preview</strong> · ${words(view.quoteWords(line.split.reason, rfq))}</p>` : "";
    return `<section class="rfq-compare-line" data-rfq-scenario-line>
      <h3>${view.comparisonItem(line)}</h3>
      <p><strong>${headline}</strong> · ${words(view.quoteWords(line.why, rfq))}</p>
      ${view.comparisonAwarded(rfq, line, false)}
      ${line.offers.length ? comparisonTable(view, rfq, line, weighted) + costChart(line, weighted) : UI.recordEmpty("No quotes for this line")}
      ${split}</section>`;
  }).join("");
}

function controls(comparison, company) {
  return `<p><strong>Company rule</strong> · ${esc(ruleName(comparison.rule))} · ${methods[company.method]}</p>
    <ul class="rfq-compare-method">
      <li>Total cost uses ${words(comparison.basis?.replace("; ", ". "))}.</li>
      <li>The lowest cost gets full price marks. The longest credit gets full payment marks.
        Other quotes get a share of those marks.</li>
      <li>Delivery history uses on-time receipts and quick order replies. Quality uses how much was accepted.
        The weighted average gives a score out of 100.</li>
      ${company.weights ? `<li>Company weights apply only to weighted score · ${weightFields.map(([key, label]) =>
        `${label} ${esc(company.weights[key])}`).join(" · ")}</li>` : ""}
    </ul>
    ${company.weights ? `<form class="rfq-compare-controls" data-compare-controls>
      <label>Try a method<select name="method">
        ${Object.entries(methods).map(([key, label]) => `<option value="${key}" ${key === company.method ? "selected" : ""}>${label}</option>`).join("")}
      </select></label>
      <fieldset data-compare-weights ${company.method === "weighted" ? "" : "hidden"}>
        <legend>Trial weights</legend>
        ${weightFields.map(([key, label]) => `<label>${label}<input type="number" min="0" max="1000000" step=".000001"
          name="${key}" value="${esc(company.weights?.[key])}" required></label>`).join("")}
      </fieldset>
      <label>Annual funding rate (%)<input type="number" name="annual_rate" min="0" max="100" step=".000001" placeholder="Enter to value credit"></label>
      <label class="rfq-compare-toggle"><input type="checkbox" name="allow_split" checked> Try split suppliers</label>
      <button class="btn btn-sm" type="reset">Reset trial</button>
      <small class="cell-muted">Trial only. Cash value uses the unpaid invoice amount, the rate you enter and the quoted credit days.</small>
    </form>
    <p class="note-line" role="status" data-compare-status></p>` : ""}`;
}

function trialComparison(rfq) {
  const explanation = rfq.comparison.lines.find((line) => line.explanation?.trial)?.explanation;
  if (!explanation) return "";
  return `<section class="card card-body" data-rfq-trial hidden aria-label="Try different weights">
    <div class="rfq-panel-title"><h2>Try different weights</h2><button type="button" class="btn btn-sm" data-rfq-close-panel>Close trial</button></div>
    ${controls(rfq.comparison, { method: explanation.method, weights: explanation.trial.weights })}
    <div data-compare-results></div></section>`;
}

function wireTrial(view, host, rfq) {
  const form = host.querySelector("[data-compare-controls]");
  if (!form) return;
  const comparison = rfq.comparison;
  const status = host.querySelector("[data-compare-status]");
  const output = host.querySelector("[data-compare-results]");
  const update = () => {
    const fields = form.elements;
    const method = fields.method.value;
    const weighted = method === "weighted";
    const fieldset = form.querySelector("[data-compare-weights]");
    fieldset.hidden = fieldset.disabled = !weighted;
    const weights = weightFields.map(([key]) => fixed(fields.namedItem(key).value, 6));
    if (!form.checkValidity() || (weighted && !weights.some((value) => value > 0n))) {
      status.textContent = "Enter valid values and give at least one weight a value above zero.";
      output.hidden = true;
      return;
    }
    output.hidden = false;
    const lines = comparison.lines.map((line) =>
      trialLine(view, line, method, weights, fields.allow_split.checked, fields.annual_rate.value));
    const trial = { ...rfq, comparison: { ...comparison, lines } };
    output.innerHTML = results(view, trial, method);
    view.wireSources(output, rfq);
    status.textContent = "Trial updated.";
  };
  form.addEventListener("input", update);
  form.addEventListener("reset", () => setTimeout(update, 0));
  form.addEventListener("submit", (event) => event.preventDefault());
  update();
  status.textContent = "";
}

function awardSelection(view, host, rfq) {
  const choices = {}, splits = {};
  const bySupplier = new Map();
  const late = new Set();
  let short = false, override = false;
  let total = 0n;
  const seenQuotes = new Set();
  let selectedLines = 0;
  for (const line of rfq.comparison.lines) {
    const no = line.rfq_line_no;
    const picked = host.querySelector(`input[name="pick-${no}"]:checked:not(:disabled)`);
    if (!picked) continue;
    selectedLines++;
    const split = picked.value === "__split__";
    const parts = split ? JSON.parse(picked.dataset.parts) : [[picked.value, line.qty]];
    if (split) splits[no] = parts;
    else choices[no] = picked.value;
    for (const [code] of parts) {
      const offer = line.offers.find((entry) => entry.supplier_code === code);
      const name = offer.supplier_name;
      bySupplier.set(code, { name, count: (bySupplier.get(code)?.count || 0) + 1 });
      if (offer.flags?.some((flag) => flag.startsWith("delivers "))) late.add(name);
      override ||= !offer.compliant;
      if (!split) total += fixed(offer.value, 2);
      if (!seenQuotes.has(offer.quote_no)) {
        const quote = rfq.comparison.suppliers.find((entry) => entry.quote_no === offer.quote_no);
        total += fixed(quote?.freight, 2) + fixed(quote?.packing_forwarding, 2);
        seenQuotes.add(offer.quote_no);
      }
    }
    short ||= line.qualifying < rfq.comparison.min_quotes;
    override ||= picked.dataset.needsReason === "true";
  }
  const soleQuote = seenQuotes.size === 1 ? rfq.comparison.suppliers.find((quote) => seenQuotes.has(quote.quote_no)) : null;
  const splitAward = Object.keys(splits).length > 0;
  const inclusive = !splitAward && soleQuote?.lines_quoted === selectedLines && soleQuote.total_with_gst != null
    ? UI.money(soleQuote.total_with_gst, true) : "";
  return { choices, splits, short, override, late, selectedLines, inclusive,
    suppliers: [...bySupplier.values()].map(({ name, count }) => `${name} · ${plural(count, "line")}`).join(" · "),
    value: splitAward ? "" : UI.money(view.comparisonCost(total), true) };
}

function wireAward(view, host, rfq) {
  const button = host.querySelector("#awardBtn");
  if (!button) return;
  const note = host.querySelector("#awardNote");
  const reason = host.querySelector("#awardReason");
  const reasonLabel = reason.closest("label");
  const summary = host.querySelector("[data-award-selection]");
  const guidance = host.querySelector("[data-award-guidance]");
  const regret = host.querySelector("#regretNotes");
  // the Award action sits in the page header; the choices and the reason stay on the Quotes tab
  const top = host.querySelector("#awardTop");
  if (top) top.addEventListener("click", () => {
    const tab = host.querySelector('[role="tab"][data-tab="quotes"], [role="tab"][aria-controls$="quotes"]');
    if (tab && tab.getAttribute("aria-selected") !== "true") tab.click();
    button.click();
  });
  const supplierPicks = [...host.querySelectorAll('input[name="rfq-supplier"]')];
  const linePicks = [...host.querySelectorAll('input[name^="pick-"]')];
  const pending = rfq.comparison.lines.filter((line) => !line.awarded).length;
  const update = () => {
    const selection = awardSelection(view, host, rfq);
    const { short, override, late, selectedLines, suppliers, value, inclusive } = selection;
    for (const pick of supplierPicks) {
      pick.checked = selectedLines === pending && Object.keys(selection.choices).length === pending
        && Object.values(selection.choices).every((code) => code === pick.value);
    }
    if (regret && rfq.kind !== "period") {  // the note goes out with the award that completes the RFQ
      regret.disabled = selectedLines < pending;
      regret.closest("label").title = regret.disabled ? "Sent when the RFQ is fully awarded" : "";
    }
    reasonLabel.hidden = !(short || override || late.size);
    reason.required = !reasonLabel.hidden;
    button.disabled = !selectedLines;
    if (top) top.disabled = !selectedLines;
    summary.textContent = selectedLines ? "Award: " + [suppliers, value && `${value} before GST${inclusive ? ` (${inclusive} incl. GST)` : ""}`].filter(Boolean).join(" · ")
      : "Choose a supplier for at least one line.";
    const selected = rfq.comparison.lines.filter((line) => selection.choices[line.rfq_line_no] || selection.splits[line.rfq_line_no]);
    const recommendation = selected.length === 1 && !selected[0].supplier_allocation
      ? view.quoteWords(selected[0].why, rfq)
      : selected.length ? "The recommended choices are marked Recommended." : "";
    guidance.textContent = [
      late.size ? `Late delivery from ${[...late].join(", ")}.` : "",
      short ? "Too few qualifying quotes on the selected lines. Manager approval may be required." : "",
      override ? "Give a reason for choosing outside the recommended lowest-cost offer." : "",
      recommendation,
    ].filter(Boolean).join(" ");
    guidance.classList.toggle("rfq-compare-risk", Boolean(late.size || short || override));
    note.textContent = "";
    return selection;
  };
  for (const pick of linePicks) pick.addEventListener("change", update);
  for (const pick of supplierPicks) pick.addEventListener("change", () => {
    for (const input of linePicks) {
      if (input.value === pick.value && !input.disabled) input.checked = true;
    }
    update();
  });
  update();
  button.addEventListener("click", async () => {
    const { choices, splits } = update();
    if (button.disabled) return;
    const words = reason.required ? reason.value.trim() : "";
    if (reason.required && !words) {
      note.textContent = "Enter an award reason.";
      reason.focus();
      return;
    }
    const confirmed = await UI.confirmAction({ title: `Award ${rfq.id} as selected?`,
      message: [summary.textContent, guidance.textContent, words && `Reason · ${words}`].filter(Boolean).join(" · ") });
    if (!confirmed || !button.isConnected) return;
    await saveAward(view, host, rfq, button, note, {
      choices, splits, reason: words, ...(regret ? { [rfq.kind === "period" ? "regret_notes" : "tell_others"]: regret.checked && !regret.disabled } : {}),
    });
  });
  if (Router.context?.params.award === "1") button.scrollIntoView({ block: "nearest" });
}

async function fillAwardOrders(host, rfq) {
  const banner = host.querySelector("[data-award-orders]");
  const trail = host.querySelector("[data-rfq-trail]");
  if (!trail || rfq.kind === "period") return;
  const lines = rfq.comparison.lines.filter((line) => line.awarded).map((line) => line.rfq_line_no);
  if (!lines.length) return;
  const query = new URLSearchParams(lines.map((line) => ["line", line]));
  for (const delay of [0, 1000, 2000, 3000, 4000]) {
    if (delay) await new Promise((resolve) => setTimeout(resolve, delay));
    if (!trail.isConnected) return;
    const result = await API.getJSON(`/api/rfqs/${encodeURIComponent(rfq.id)}/award-orders?${query}`).catch(() => null);
    if (!result || !trail.isConnected) return;
    trail.innerHTML = RfqsView.recordTrail(rfq, result);
    if (result.orders.length) {
      const orders = result.orders.map(({ no }) => UI.documentNumber(no, { href: `#/purchase-orders/${encodeURIComponent(no)}`, showType: false }));
      host.querySelectorAll("[data-award-po]").forEach((cell) => { cell.innerHTML = orders.join("<br>"); });
      if (banner) banner.innerHTML = `<strong>${rfq.status === "awarded" ? "Awarded" : "Some lines awarded"}</strong> · ${orders.join(", ")}`;
    }
    if (result.ready) return;
  }
}

export async function saveAward(view, host, rfq, button, note, payload) {
  if (button.disabled) return;
  button.disabled = true;
  try {
    const response = await API.postJSON(`/api/rfqs/${encodeURIComponent(rfq.id)}/award`, payload);
    if (!response.ok) {
      note.textContent = view.failWords(response, "The selection was not saved.");
      return;
    }
    const data = response.data;
    const proposed = data.status === "waiting" || data.status === "award_proposed";
    const conditional = data.conditional?.length;
    const destination = proposed ? `Waiting for ${data.approver_name || "the Manager"}`
      : conditional ? "Supplier team to activate the supplier before ordering"
        : data.complete ? "Purchasing to create the orders" : "Buyer to select suppliers for the remaining lines";
    const outcome = proposed ? "award proposed" : conditional ? "conditional award saved" : "suppliers selected";
    UI.toast(`${rfq.id} · ${outcome} · ${destination}`, "success",
      data.complete && !proposed && !conditional ? "#/purchase-orders" : `#/rfqs/${encodeURIComponent(rfq.id)}`);
    if (!button.isConnected) return;
    await view.renderDetail(host, rfq.id);
  } catch {
    if (note.isConnected) note.textContent = "The server could not be reached. Reload the RFQ before trying again.";
  } finally {
    if (button.isConnected) button.disabled = false;
  }
}

const routes = {
  contract: "Contract price", single_source: "Single source", emergency: "Emergency buy",
  reorder: "Reorder from the known supplier", rfq: "Quotation", direct: "Direct buy",
  best_vendor: "Buy from the preferred supplier",
};

function routeLabel(route, minimum) {
  return route === "rfq" && minimum ? `Quotation · ${plural(minimum, "quote")} needed`
    : (routes[route] || route || "Buying route");
}

function requestRouteDetails(record) {
  const lines = (record.lines || []).filter(({ source }) => source);
  const groups = Map.groupBy(lines, ({ source }) => JSON.stringify([source.route || source.method,
    source.min_quotes, source.rule, source.reason, source.agreement, source.checks]));
  if (!groups.size) return "";
  return `<section class="u-mb-2" aria-label="Buying routes">
    ${[...groups.values()].map((group) => {
      const { source } = group[0];
      return `<details class="rfq-buying-explanation">
        <summary>${groups.size > 1 ? `${esc(group.map((line) => line.name).join(", "))} · ` : ""}${
          esc(routeLabel(source.route || source.method, source.min_quotes))}</summary>
        ${source.rule ? `<p>Company rule · ${esc(ruleName(source.rule))}</p>` : ""}
        ${source.reason ? `<p>${words(source.reason)}</p>` : ""}
        ${source.checks?.length ? `<ul>${source.checks.map(({ detail, passed }) =>
          `<li>${words(detail)} · ${passed ? "Met" : "Not met"}</li>`).join("")}</ul>` : ""}
        ${source.agreement === "pending" ? "<p>Waiting for the approver to agree.</p>" : ""}
        ${Nav.canOpen("configuration", "buying-rules") ? `<a href="${config}">Configuration · Buying rules</a>` : ""}
      </details>`;
    }).join("")}</section>`;
}

function installRequestRoutes(view) {
  if (!view) return;
  if (view.routeActions) {
    const originalRouteActions = view.routeActions;
    view.routeActions = function (record) {
      return requestRouteDetails(record) + originalRouteActions.call(this, record);
    };
  }
}

export function install(view) {
  UI.loadStyles("/css/record-page.css", "/css/rfq-compare.css");
  view.trialComparison = trialComparison;
  view.standardCostRow = standardCostRow;
  view.selectionSummary = selectionSummary;
  view.wireAward = function (host, rfq) {
    wireAward(this, host, rfq);
    wireTrial(this, host, rfq);
    void fillAwardOrders(host, rfq);
  };
  const originalWire = view.wireSources;
  view.wireSources = function (host, rfq) {
    originalWire.call(this, host, rfq);
    void fillOfferEvidence(host, rfq);
  };
  const originalInvitation = view.suppliersInsight;
  view.suppliersInsight = function (rfq) {
    const groups = Map.groupBy(rfq.lines || [], ({ reason, route }) => JSON.stringify([reason, route]));
    return originalInvitation.call(this, { ...rfq, lines: [...groups.values()].map((group) => ({
      ...group[0], name: group.length === rfq.lines?.length ? "All items" : group.map((line) => line.name).join(", "),
    })) });
  };
  const requestRoutes = () => installRequestRoutes(typeof RequisitionsView === "undefined" ? null : RequisitionsView);
  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", requestRoutes, { once: true });
  else requestRoutes();
}
