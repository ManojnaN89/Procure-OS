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

function offerEvidence(line, offer, kind = "all") {
  return `<div data-offer-evidence="${kind}" data-line="${esc(line.rfq_line_no)}" data-quote="${esc(offer.quote_no)}"></div>`;
}

async function fillOfferEvidence(host, rfq) {
  const slots = [...host.querySelectorAll("[data-offer-evidence]:not([data-filled])")];
  if (!slots.length) return;
  slots.forEach((slot) => { slot.dataset.filled = ""; });
  if (!selectionReads.has(rfq)) {
    selectionReads.set(rfq, API.getJSON(`/api/rfqs/${encodeURIComponent(rfq.id)}/selection-explanation`).catch(() => ({})));
  }
  const evidence = await selectionReads.get(rfq);
  for (const slot of slots) {
    if (!slot.isConnected) continue;
    const offer = evidence[slot.dataset.line]?.[slot.dataset.quote];
    if (!offer) continue;
    const qty = offer.ppv_qty ? ` for ${esc(UI.quantity(offer.ppv_qty, offer.ppv.uom))}` : "";
    const ppv = offer.ppv ? `PPV vs standard${qty} · ${PriceVariance.figure(offer.ppv, "quoted")}` : "";
    const why = offer.why.length > 0;
    if (ppv && (slot.dataset.offerEvidence === "ppv" || slot.dataset.offerEvidence === "all" && !why)) {
      slot.innerHTML = `<small>${ppv}</small>`;
    }
    if (slot.dataset.offerEvidence === "ppv") continue;
    const reasons = why ? offer.why : offer.why_not;
    if (!reasons.length) continue;
    slot.insertAdjacentHTML("beforeend", `<div class="rfq-selection-reasons${why ? "" : " rfq-compare-risk"}">
      <strong>${why ? "Why this supplier" : "Why not"}</strong><ul>${reasons.map((reason, index) =>
        `<li>${words(reason)}${why && ppv && index === 0 ? ` · ${ppv}` : ""}</li>`).join("")}</ul></div>`);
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
    ? `<br>${risk(`${money(offer.cost_premium)} dearer than the lowest qualifying full quote`)}` : "") + offerEvidence(line, offer, "ppv");
  const companyTerms = rfq.payment_terms;
  const rows = [
    ["Total cost compared", price],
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
    ["Company recommendation", (offer) => offerEvidence(line, offer, "reasons")],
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

function openComparison(view, host, rfq, opener) {
  const comparison = rfq.comparison;
  const explanation = comparison.lines.find((line) => line.explanation)?.explanation;
  const company = { method: explanation?.method || "total_cost", weights: explanation?.trial?.weights };
  const canAward = comparison.can_award && comparison.lines.some((line) => !line.awarded) && !view.roundPending(rfq);
  const pending = comparison.lines.filter((line) => !line.awarded);
  const recommended = pending[0]?.recommended;
  const supplier = pending[0]?.offers.find((offer) => offer.supplier_code === recommended)?.supplier_name;
  const direct = canAward && rfq.kind !== "period" && supplier && pending.every((line) => line.recommended === recommended);
  const review = `<a class="btn${direct ? "" : " btn-primary"}" data-open-live-award href="#/rfqs/${encodeURIComponent(rfq.id)}?tab=quotes&award=1">${
    direct ? "Choose a different supplier" : "Review award"}</a>`;
  const reasonRequired = direct && pending.some((line) => line.qualifying < comparison.min_quotes || line.cheapest !== recommended);
  const panel = UI.openPreview(host, {
    id: "rfqComparePanel", title: "Quote comparison", number: rfq.id, status: statusBadge(rfq.status),
    href: `#/rfqs/${encodeURIComponent(rfq.id)}`,
    footer: canAward ? `${review}${direct ? `<button type="button" class="btn btn-primary" data-award-recommended>Award to ${esc(supplier)}</button>` : ""}` : "",
    body: (direct ? `<label class="field">${reasonRequired ? "Award reason" : "Award note (optional)"}
        <textarea rows="2" data-recommended-note></textarea></label><p class="note-line" role="status" data-recommended-status></p>` : "") +
      controls(comparison, company) + `<div data-compare-results>${results(view, rfq, company.method)}</div>
      <details class="more"><summary>Supplier details and sorting</summary>
        ${view.comparisonReasons(rfq)}${view.comparisonLines(rfq, { select: false })}</details>${view.roundCharts(rfq)}
      <div data-record-activity></div>`,
  }, { opener });
  void UI.activity(panel.querySelector("[data-record-activity]"), { type: "rfq", id: rfq.id });
  panel.classList.add("rfq-compare-panel");
  panel.querySelector("[data-award-recommended]")?.addEventListener("click", (event) => {
    const reason = panel.querySelector("[data-recommended-note]");
    const note = panel.querySelector("[data-recommended-status]");
    if (reasonRequired && !reason.value.trim()) {
      note.textContent = "Enter a reason to award with too few qualifying quotes or at more than the lowest total cost.";
      reason.focus();
      return;
    }
    const choices = Object.fromEntries(pending.map((line) => [line.rfq_line_no, recommended]));
    void saveAward(view, host, rfq, event.currentTarget, note, { choices, reason: reason.value.trim() }, panel);
  });
  panel.querySelector("[data-open-live-award]")?.addEventListener("click", (event) => {
    const award = host.querySelector("#rfqOpenAward");
    if (!award) return;
    event.preventDefault();
    panel.requestPanelClose(false);
    award.click();
  });
  const form = panel.querySelector("[data-compare-controls]");
  const status = panel.querySelector("[data-compare-status]");
  const output = panel.querySelector("[data-compare-results]");
  if (!form) { view.wireSources(panel, rfq); return; }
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
  form.querySelector("[data-compare-weights]").disabled = company.method !== "weighted";
  form.addEventListener("input", update);
  form.addEventListener("reset", () => setTimeout(update, 0));
  form.addEventListener("submit", (event) => event.preventDefault());
  view.wireSources(panel, rfq);
  update();
  status.textContent = "";
}

async function submitAward(view, host, rfq, button) {
  const note = host.querySelector("#awardNote");
  const reason = host.querySelector("#awardReason");
  const regret = host.querySelector("#regretNotes");
  const choices = {}, splits = {};
  const late = [];
  let override = false;
  for (const picked of host.querySelectorAll('input[type="radio"][name^="pick-"]:checked')) {
    const number = picked.name.replace("pick-", "");
    const line = rfq.comparison.lines.find(({ rfq_line_no }) => String(rfq_line_no) === number);
    if (!line) continue;
    const split = picked.value === "__split__";
    if (split) splits[number] = JSON.parse(picked.dataset.parts);
    else choices[number] = picked.value;
    const selected = split ? splits[number].map(([code]) => code) : [picked.value];
    for (const offer of line.offers.filter((offer) => selected.includes(offer.supplier_code))) {
      if (offer.flags?.some((flag) => flag.startsWith("delivers "))) late.push(offer.supplier_name);
    }
    override ||= line.qualifying < rfq.comparison.min_quotes
      || (split ? !line.split?.worthwhile : selected[0] !== line.recommended || selected[0] !== line.cheapest);
  }
  if (!Object.keys(choices).length && !Object.keys(splits).length) {
    note.textContent = "Select a supplier or split for at least one line.";
    return;
  }
  if ((override || late.length) && !reason?.value.trim()) {
    note.textContent = late.length ? `Give a reason to select a late quote from ${[...new Set(late)].join(", ")}.`
      : "Enter a reason for an override or too few qualifying quotes.";
    note.classList.toggle("rfq-compare-risk", late.length > 0);
    reason?.focus();
    return;
  }
  note.textContent = "";
  note.classList.remove("rfq-compare-risk");
  if (late.length || rfq.kind === "period") {
    const confirmation = UI.confirmAction({ title: `Award ${rfq.id} as selected?`, confirmLabel: "Yes",
      cancelLabel: "Not yet", danger: late.length > 0,
      message: late.length ? `Late delivery from ${[...new Set(late)].join(", ")}. The buyer’s reason will be recorded.` : "" });
    const [cancel, confirm] = document.querySelectorAll(".suite-confirm[open] .suite-confirm-actions button");
    if (confirm) confirm.id = "awardBtnYes";
    if (cancel) cancel.id = "awardBtnNo";
    if (!await confirmation || !button.isConnected) return;
  }
  await saveAward(view, host, rfq, button, note, {
    choices, splits, reason: reason?.value.trim() || "", ...(regret ? { regret_notes: regret.checked } : {}),
  });
}

async function toastAwardOrders(rfq, lines) {
  if (!lines.length) return;
  const query = new URLSearchParams(lines.map((line) => ["line", line]));
  let orders = [];
  for (const delay of [0, 1000, 2000, 3000, 4000]) {
    if (delay) await new Promise((resolve) => setTimeout(resolve, delay));
    const result = await API.getJSON(`/api/rfqs/${encodeURIComponent(rfq.id)}/award-orders?${query}`).catch(() => null);
    if (!result) break;
    orders = result.orders;
    if (result.ready && orders.every((order) => order.status !== "draft")) break;
  }
  if (!orders.length) return;
  const detail = orders.map((order) => `${order.no} · ${order.message}${order.stage === "approval" && order.next_owner
    ? ` from ${order.next_owner}` : ""}`).join(" · ");
  const href = orders.length === 1 ? `#/purchase-orders/${encodeURIComponent(orders[0].no)}` : "#/purchase-orders";
  UI.toast(detail, "success", href);
}

async function saveAward(view, host, rfq, button, note, payload, panel) {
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
    const destination = proposed ? `Waiting for ${data.approver_name || "the purchase manager"}`
      : conditional ? "Supplier team to activate the supplier before ordering"
        : data.complete ? "Purchasing to create the orders" : "Buyer to select suppliers for the remaining lines";
    const outcome = proposed ? "award proposed" : conditional ? "conditional award saved" : "suppliers selected";
    UI.toast(`${rfq.id} · ${outcome} · ${destination}`, "success",
      data.complete && !proposed && !conditional ? "#/purchase-orders" : `#/rfqs/${encodeURIComponent(rfq.id)}`);
    const conditionalLines = new Set((data.conditional || []).map((entry) => entry.split(":", 1)[0]));
    const awardedLines = Object.entries(data.awarded || {}).filter(([line, suppliers]) =>
      !conditionalLines.has(line) || suppliers.includes(", ")).map(([line]) => line);
    if (!proposed) void toastAwardOrders(rfq, awardedLines);
    panel?.requestPanelClose(false);
    if (host.id !== "appContent") { Router.go(`rfqs/${encodeURIComponent(rfq.id)}`); return; }
    if (!host.querySelector("#awardBtn") && !host.querySelector("#rfqOpenAward")) return;
    await view.renderDetail(host, rfq.id);
    const updated = host.querySelector("#awardNote");
    if (updated && (proposed || conditional)) updated.textContent = data.message || destination;
    UIFlow.next("rfq", rfq.id, host.querySelector("#rfqNext"));
  } catch {
    if (note.isConnected) note.textContent = "The server could not be reached. Reload the RFQ before trying again.";
  } finally {
    if (button.isConnected) button.disabled = false;
  }
}

function routeDetails(view, rfq) {
  const lines = (rfq.lines || []).filter((line) => line.route || line.reason || line.route_rule);
  const groups = Map.groupBy(lines, (line) => JSON.stringify([line.route, line.route_rule, line.reason]));
  const bands = [...new Set((rfq.comparison?.lines || []).map((line) => line.explanation?.buying_rule).filter(Boolean))];
  const minimum = rfq.comparison?.min_quotes ?? rfq.min_quotes;
  const minimumSource = rfq.min_quotes_rule || rfq.comparison?.min_quotes_rule || "";
  const minimumText = minimumSource.startsWith("category ")
    ? `The ${minimumSource.slice(9)} category needs at least ${plural(minimum, "quote")}.`
    : minimumSource === "setting min_quotes_default" ? `The company default is ${plural(minimum, "quote")}.`
      : minimumSource ? `${ruleName(minimumSource)} requires ${plural(minimum, "quote")}.` : "";
  if (!groups.size && !minimum) return "";
  return `<details class="rfq-buying-explanation u-mb-2">
    <summary>${minimum ? `Quotation · ${plural(minimum, "quote")} needed` : "Buying route"}</summary>
    ${bands.map((band) => `<p>${words(band.replace(/buying_route/gi, "Buying rules"))}</p>`).join("")}
    ${minimum && minimumText ? `<p>${esc(minimumText)}</p>` : ""}
    ${[...groups.values()].map((group) => {
      const line = group[0];
      const reason = line.reason?.replace(/^quotation: (.*?) needs \d+ quotes?\b/i, "Estimated value over the buying window is $1")
        .replace(" (failed: ", " (earlier routes checked: ") || view.routeWords(line);
      return `<p>${groups.size > 1 ? `<strong>${esc(group.map((item) => item.name).join(", "))}</strong> · ` : ""}
        ${!bands.length && line.route_rule ? `${esc(ruleName(line.route_rule))} · ` : ""}
        ${words(reason)}</p>`;
    }).join("")}
    ${rfq.status === "draft" && rfq.request_no && Auth.can("rfq.create")
      ? `<a href="#/requisitions/${encodeURIComponent(rfq.request_no)}">Change route on the request</a> · ` : ""}
    <a href="${config}">Configuration · Buying rules</a>
  </details>`;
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
        ${source.agreement === "pending" ? "<p>Waiting for the purchase manager to agree.</p>" : ""}
        <a href="${config}">Configuration · Buying rules</a>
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
  if (!document.querySelector("[data-rfq-compare-css]")) {
    const link = document.createElement("link");
    link.rel = "stylesheet";
    link.href = "/css/rfq-compare.css";
    link.dataset.rfqCompareCss = "";
    document.head.append(link);
  }
  const originalWire = view.wireSources;
  const originalLineDetail = view.comparisonLineDetail;
  view.comparisonLineDetail = function (rfq, entry, name, canPick) {
    const detail = originalLineDetail.call(this, rfq, entry, name, canPick);
    return detail.replace(/<\/section>\s*$/, `${offerEvidence(entry.line, entry.offer)}</section>`);
  };
  view.wireSources = function (host, rfq) {
    const existing = host.querySelector("[data-rfq-compare]");
    const panelTable = host.matches("#rfqListPanel") && host.querySelector("[data-rfq-supplier-comparison]");
    if (!existing && panelTable) panelTable.insertAdjacentHTML("beforebegin",
      '<button type="button" class="btn btn-sm u-mb-2" data-rfq-compare>Compare side by side</button>');
    for (const button of host.querySelectorAll("[data-rfq-compare]")) {
      button.onclick = (event) => {
        event.stopImmediatePropagation();
        openComparison(this, host, rfq, button);
      };
    }
    const award = host.querySelector("#awardBtn");
    if (host.id === "appContent" && award && !award.dataset.compareAward) {
      award.dataset.compareAward = "";
      if (rfq.kind !== "period") {
        const picks = [...host.querySelectorAll('input[type="radio"][name^="pick-"]')];
        const updateLabel = () => {
          const selected = [...new Set(picks.filter((pick) => pick.checked).map((pick) => pick.value))];
          const code = selected.length === 1 ? selected[0] : null;
          const name = rfq.comparison.suppliers.find((supplier) => supplier.code === code)?.name;
          award.textContent = name ? `Award to ${name}` : code === "__split__" ? "Award to split suppliers" : "Award to selected suppliers";
        };
        for (const pick of picks) pick.addEventListener("change", updateLabel);
        updateLabel();
        const reason = host.querySelector("#awardReason");
        const label = reason?.closest("label")?.firstChild;
        if (label?.nodeType === Node.TEXT_NODE) label.textContent = "Award note ";
      }
      award.addEventListener("click", (event) => {
        event.stopImmediatePropagation();
        submitAward(this, host, rfq, award);
      }, { capture: true });
      if (Router.context?.params.award === "1") host.querySelector("#rfqOpenAward")?.click();
    }
    originalWire.call(this, host, rfq);
    void fillOfferEvidence(host, rfq);
  };
  const originalItems = view.itemsTable;
  view.itemsTable = function (rfq, showTerms) {
    return routeDetails(this, rfq) + originalItems.call(this, rfq, showTerms);
  };
  const originalInvitation = view.suppliersInsight;
  view.suppliersInsight = function (rfq, collapsed) {
    const groups = Map.groupBy(rfq.lines || [], ({ reason, route }) => JSON.stringify([reason, route]));
    return originalInvitation.call(this, { ...rfq, lines: [...groups.values()].map((group) => ({
      ...group[0], name: group.length === rfq.lines?.length ? "All items" : group.map((line) => line.name).join(", "),
    })) }, collapsed);
  };
  const requestRoutes = () => installRequestRoutes(typeof RequisitionsView === "undefined" ? null : RequisitionsView);
  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", requestRoutes, { once: true });
  else requestRoutes();
}
