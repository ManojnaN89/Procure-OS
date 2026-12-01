/** Short decision reasons and the recorded facts behind them. */
const Why = {
  render({ title = "Why", reasons = [], rule = "", rows = [], note = "" } = {}) {
    const chips = reasons.filter(Boolean);
    const facts = rows.filter(([, value]) => value !== null && value !== undefined && value !== "");
    if (!chips.length && !rule && !facts.length && !note) return "";
    const details = rule || facts.length || note
      ? `<details class="why"><summary>${chips.length ? "Details" : "Why?"}</summary><div class="why-pop">
        <div class="why-title">${escapeHtml(title)}</div>
        ${rule ? `<div class="why-rule">${escapeHtml(rule)}</div>` : ""}
        ${facts.length ? `<dl class="why-rows">${facts.map(([k, v]) => `<dt>${escapeHtml(k)}</dt><dd>${escapeHtml(v)}</dd>`).join("")}</dl>` : ""}
        ${note ? `<div class="why-note">${escapeHtml(note)}</div>` : ""}
      </div></details>` : "";
    if (!chips.length) return details;
    return `<div class="why-summary"><strong>Why</strong><ul class="why-chips">${chips.map((reason) =>
      `<li>${escapeHtml(reason)}</li>`).join("")}</ul>${details}</div>`;
  },

  route({ rule, reason, checks = [], minQuotes }) {
    const deciding = reason ? reason.split(" (failed: ", 1)[0] : checks.findLast((check) => check.passed)?.detail;
    return this.render({
      title: "Buying route",
      rule: ruleName(rule),
      reasons: [deciding],
      rows: [
        ...(minQuotes ? [["Quotes required", minQuotes]] : []),
        ...checks.map((check) => [check.detail, check.passed ? "Passed" : "Not met"]),
      ],
    });
  },

  approval(approval, { who, tier, note } = {}) {
    if (!approval?.rule_code) return this.render({ title: "Approval routing", reasons: [who, tier], note });
    const rule = `${approval.rule_code} v${approval.rule_version}`;
    return this.render({
      title: "Approval routing",
      reasons: [who, tier, approval.band ? `Band ${approval.band}` : "", `Rule ${rule}`],
      note,
    });
  },

  invoice(why) {
    return why ? this.render({
      title: "Payment block",
      reasons: [why.cause, why.next_action],
      note: why.detail,
    }) : "";
  },

  need(check) {
    return `<div class="why-context-line">
      ${UI.pill(check.outcome, check.outcome === "Go" ? "done" : "waiting")}${this.render(check)}
    </div>`;
  },

  vendor(offer) {
    return [
      offer.vendor_score == null ? "Vendor score unavailable" : `${formatQty(offer.vendor_score)}/100`,
      offer.on_time == null ? "No on-time history" : `${formatQty(offer.on_time)}% on time`,
      offer.accepted == null ? "No quality history" : `${formatQty(offer.accepted)}% accepted`,
    ];
  },

  supplier(explanation, { showOffers = true } = {}) {
    if (!explanation) return "";
    const rule = ruleName(explanation.rule) || explanation.rule;
    const method = explanation.method === "weighted" ? "Weighted score" : "Total cost";
    const credit = explanation.input_credit ? "Input credit applied to comparison" : "GST included in comparison";
    const offers = explanation.offers || [];
    const names = offers.filter((offer) => offer.recommended).map((offer) => offer.name);
    const dropped = offers.filter((offer) => offer.dropped.length);
    const rows = offers.map((offer) => {
      const risks = [offer.status, ...offer.risks].filter(Boolean).join(" · ");
      return `<tr class="${offer.recommended ? "why-recommended" : ""}">
        <th scope="row">${escapeHtml(offer.name)} <span class="doc-no">${escapeHtml(offer.quote)}</span>
          ${offer.recommended ? UI.pill("Recommended", "approved", { dot: false }) : ""}</th>
        <td>${offer.dropped.length ? "Dropped" : escapeHtml(offer.partial ? "Partial quote" : offer.rank ?? "")}
          ${offer.score == null ? "" : `<div>${escapeHtml(offer.score)}/100</div>`}</td>
        <td>${UI.money(offer.cost, true)}<div class="cell-muted">GST ${UI.money(offer.gst, true)} · With GST ${UI.money(offer.landed, true)}</div>
          <div class="cell-muted">${escapeHtml(offer.gst_credit)}${offer.partial ? " · Full-line cost" : ""}</div></td>
        <td>${escapeHtml(offer.delivery)}</td>
        <td>${this.vendor(offer).map(escapeHtml).join("<br>")}</td>
        <td>${escapeHtml(offer.payment)}</td>
        <td>${escapeHtml(risks)}</td>
      </tr>`;
    });
    return `<div class="why-supplier">
      ${!showOffers && names.length ? `<div class="why-title">Recommended · ${escapeHtml(names.join(", "))}</div>` : ""}
      ${this.render({ title: "Supplier recommendation", reasons: explanation.reasons, rule, rows: [
        ["Method", method], ["GST", credit],
      ] })}
      ${explanation.trade_offs?.length ? `<ul class="why-context" aria-label="Trade-offs">${explanation.trade_offs.map((line) =>
        `<li>${escapeHtml(line)}</li>`).join("")}</ul>` : ""}
      ${showOffers && rows.length ? `<details class="why-compare"><summary>Compare quotes</summary><div class="table-wrap">
        <table class="table"><thead><tr><th>Supplier</th><th>Rank</th><th>Total cost</th><th>Delivery</th>
        <th>Vendor score and history</th><th>Payment</th><th>Risks</th></tr></thead><tbody>${rows.join("")}</tbody></table>
      </div></details>` : ""}
      ${showOffers && dropped.length ? `<ul class="why-context" aria-label="Dropped quotes">${dropped.map((offer) =>
        `<li>Dropped · ${escapeHtml(offer.name)} (${escapeHtml(offer.quote)}) · ${escapeHtml(offer.dropped.join(" · "))}</li>`).join("")}</ul>` : ""}
    </div>`;
  },

  awards(lines = [], comparison = []) {
    if (!lines.length) return "";
    return UI.card({ title: "Supplier recommendation", body: lines.map((line) => {
      const current = comparison.find((row) => row.rfq_line_no === line.line_no);
      const explanation = line.explanation || current?.explanation;
      const selected = line.selected || [line.supplier_code];
      const name = (code) => explanation?.offers.find((offer) => offer.supplier_code === code)?.name || code;
      const recommended = explanation?.recommended.map(name).join(", ");
      return `<section class="why-award"><strong>${escapeHtml(line.description)}</strong>
        <div class="cell-muted">${escapeHtml(recommended ? `Recommended · ${recommended}` : "")}
          ${selected.length ? `<div>Selected · ${escapeHtml(selected.map(name).join(", "))}</div>` : ""}</div>
        ${explanation && (!line.explanation || line.recorded === false) ? '<div class="cell-muted">Reconstructed comparison</div>' : ""}
        ${this.supplier(explanation) || this.render({ reasons: [line.reason], rule: ruleName(line.selection_rule) })}
        ${line.overridden && line.reason ? `<div class="cell-muted">Selection reason · ${escapeHtml(line.reason)}</div>` : ""}
      </section>`;
    }).join("") });
  },

  card(card) {
    if (!card) return "";
    const rows = card.why?.rows || [];
    const reasons = rows.map(([label, value]) => `${label} · ${value}`);
    return this.render({ title: "Recommendation evidence", reasons, rule: card.why?.rule });
  },
};
