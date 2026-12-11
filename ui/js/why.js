/** Short decision reasons and the recorded facts behind them. */
const Why = {
  render({ title = "Evidence", reasons = [], rule = "", rows = [], note = "", recommendation = false } = {}) {
    const points = [...reasons, rule, note].filter(Boolean);
    const facts = rows.filter(([, value]) => value !== null && value !== undefined && value !== "");
    return points.length || facts.length ? UI.insight({ title, points, rows: facts, recommendation }) : "";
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

  approval(approval, { who, tier, note, total } = {}) {
    if (!approval?.rule_code) return this.render({ title: "Approval routing", reasons: [who, tier], note });
    // the rule in plain words ("Above ₹1 L needs the Manager"), its code on hover (owner, 11 Dec)
    const words = approval.rule_words || "";
    const rule = words ? "" : ruleName(`${approval.rule_code} v${approval.rule_version}`);
    const shown = this.render({
      title: "Approval routing",
      reasons: [who, tier, words || (approval.band ? `Band ${approval.band}` : ""), rule],
      rows: [...(words ? [] : [["Approval band", approval.band]]), ["Value before GST", total == null ? "" : UI.money(total, true)]],
      note,
    });
    return words && approval.rule_label && shown ? `<div title="${escapeHtml(approval.rule_label)}">${shown}</div>` : shown;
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

  deliverySummary(description, leadDays) {
    const relative = /^Delivers (\d+ days?) (before|after) need-by$/.exec(description);
    if (relative) {
      const early = relative[2] === "before";
      return { text: `${relative[1]} ${early ? "early" : "late"}`, offset: parseInt(relative[1], 10) * (early ? -1 : 1) };
    }
    if (description === "Delivers on need-by date") return { text: "On need-by", offset: 0 };
    return { text: leadDays == null ? "—" : `In ${plural(leadDays, "day")}` };
  },

  recommendationBadge(reasons) {
    const badge = UI.statusChip("Recommended", "approved");
    const text = [...new Set(reasons.filter(Boolean).map((reason) => reason
      .replace(/(\d+ days?) (before|after) need-by\b/g, (_, days, when) => `${days} ${when === "before" ? "early" : "late"}`)
      .replace(/ across recorded receipts\b/g, "")))].slice(0, 3).join(" · ");
    if (!text) return badge;
    const id = `recommendation-why-${this.nextBadgeId = (this.nextBadgeId || 0) + 1}`;
    return `<span data-recommended-badge tabindex="0" aria-describedby="${id}">${badge}<span id="${id}"
      role="tooltip" popover="manual">${escapeHtml(text)}</span></span>`;
  },

  bindRecommendationBadges(root) {
    for (const badge of root.querySelectorAll("[data-recommended-badge]")) {
      const tip = badge.querySelector('[role="tooltip"]');
      const show = () => {
        if (tip.matches(":popover-open")) return;
        tip.showPopover();
        const anchor = badge.getBoundingClientRect();
        const { width, height } = tip.getBoundingClientRect();
        const viewport = document.documentElement;
        tip.style.left = Math.max(8, Math.min(anchor.left, viewport.clientWidth - width - 8)) + "px";
        tip.style.top = Math.max(8, anchor.bottom + height + 8 > viewport.clientHeight
          ? anchor.top - height - 4 : anchor.bottom + 4) + "px";
      };
      badge.addEventListener("mouseenter", show);
      badge.addEventListener("focus", show);
      badge.addEventListener("mouseleave", () => { if (!badge.matches(":focus")) tip.hidePopover(); });
      badge.addEventListener("blur", () => { if (!badge.matches(":hover")) tip.hidePopover(); });
      badge.addEventListener("keydown", (event) => {
        if (event.key !== "Escape" || !tip.matches(":popover-open")) return;
        event.preventDefault();
        event.stopPropagation();
        tip.hidePopover();
      });
    }
    root.addEventListener("scroll", () => {
      root.querySelectorAll("[data-recommended-badge] :popover-open").forEach((tip) => tip.hidePopover());
    }, true);
  },

  delivery(description, explanation, leadDays) {
    const wording = String(description || "").trim();
    if (!wording) return leadDays == null ? "—" : escapeHtml(plural(leadDays, "day"));
    const relative = /^Delivers (\d+ days?) (before|after) need-by$/.exec(wording);
    const onNeedBy = wording === "Delivers on need-by date";
    const lead = /^Delivers in (\d+ days?) · no need-by date$/.exec(wording);
    const base = relative || onNeedBy ? explanation?.need_by : lead ? explanation?.as_of : null;
    const timing = relative ? `${relative[1]} ${relative[2]} need-by`
      : onNeedBy ? "On need-by date" : lead ? `In ${lead[1]} · no need-by date` : wording;
    const date = base ? new Date(`${base}T00:00:00Z`) : null;
    if (!date || !Number.isFinite(date.getTime())) return escapeHtml(timing);
    const offset = Number.parseInt(relative?.[1] || lead?.[1] || "0", 10);
    date.setUTCDate(date.getUTCDate() + (relative?.[2] === "before" ? -offset : offset));
    return `<span class="u-nowrap">${escapeHtml(UI.date(date))}</span><div class="cell-muted">${escapeHtml(timing)}</div>`;
  },

  quoteRevision(quote) {
    const revision = /-R(\d+)$/.exec(quote || "")?.[1];
    return revision ? `quote revision ${revision}` : "quote";
  },

  quoteWords(value, offers = []) {
    const names = new Map();
    let text = UI.displayText(value);
    for (const offer of offers) {
      const quote = offer.quote || offer.quote_no;
      const name = offer.name || offer.supplier_name;
      if (!quote || !name) continue;
      names.set(quote, name);
      text = text.replaceAll(`${name} (${quote})`, () => `${name} · ${this.quoteRevision(quote)}`);
    }
    return text.replace(/\bRFQ-[\w-]+-R\d+\b/g, (quote) => {
      const revision = this.quoteRevision(quote);
      const name = names.get(quote);
      return name ? `${name} · ${revision}` : revision.charAt(0).toUpperCase() + revision.slice(1);
    });
  },

  supplier(explanation, { showOffers = true } = {}) {
    if (!explanation) return "";
    const rule = ruleName(explanation.rule) || explanation.rule;
    const method = explanation.method === "weighted" ? "Weighted score" : "Total cost";
    const credit = explanation.input_credit ? "Input credit applied to comparison" : "GST included in comparison";
    const offers = explanation.offers || [];
    const words = (value) => this.quoteWords(value, offers);
    const names = offers.filter((offer) => offer.recommended).map((offer) => offer.name);
    const dropped = offers.filter((offer) => offer.dropped.length);
    const rows = offers.map((offer) => {
      const risks = words([offer.status, ...offer.risks].filter(Boolean).join(" · "));
      return `<tr class="${offer.recommended ? "why-recommended" : ""}">
        <th scope="row">${escapeHtml(offer.name)} <span class="cell-muted">${escapeHtml(this.quoteRevision(offer.quote))}</span>
          ${offer.recommended ? UI.pill("Recommended", "approved", { dot: false }) : ""}</th>
        <td>${offer.dropped.length ? "Dropped" : escapeHtml(offer.partial ? "Partial quote" : offer.rank ?? "")}
          ${offer.score == null ? "" : `<div>${escapeHtml(offer.score)}/100</div>`}</td>
        <td>${UI.money(offer.cost, true)}<div class="cell-muted">GST ${UI.money(offer.gst, true)} · With GST ${UI.money(offer.landed, true)}</div>
          <div class="cell-muted">${escapeHtml(offer.gst_credit)}${offer.partial ? " · Full-line cost" : ""}</div></td>
        <td>${this.delivery(offer.delivery, explanation)}</td>
        <td>${this.vendor(offer).map(escapeHtml).join("<br>")}</td>
        <td>${escapeHtml(offer.payment)}</td>
        <td>${escapeHtml(risks)}</td>
      </tr>`;
    });
    return `<div class="why-supplier">
      ${!showOffers && names.length ? `<div class="why-title">Recommended · ${escapeHtml(names.join(", "))}</div>` : ""}
      ${this.render({ title: "Supplier recommendation", recommendation: true, reasons: (explanation.reasons || []).map(words), rule, rows: [
        ["Method", method], ["GST", credit],
      ] })}
      ${explanation.trade_offs?.length ? `<ul class="why-context" aria-label="Trade-offs">${explanation.trade_offs.map((line) =>
        `<li>${escapeHtml(words(line))}</li>`).join("")}</ul>` : ""}
      ${showOffers && rows.length ? `<details class="why-compare"><summary>Compare quotes</summary><div class="table-wrap">
        <table class="table"><thead><tr><th>Supplier</th><th>Rank</th><th>Total cost</th><th>Delivery</th>
        <th>Vendor score and history</th><th>Payment</th><th>Risks</th></tr></thead><tbody>${rows.join("")}</tbody></table>
      </div></details>` : ""}
      ${showOffers && dropped.length ? `<ul class="why-context" aria-label="Dropped quotes">${dropped.map((offer) =>
        `<li>Dropped · ${escapeHtml(offer.name)} · ${escapeHtml(this.quoteRevision(offer.quote))} · ${escapeHtml(words(offer.dropped.join(" · ")))}</li>`).join("")}</ul>` : ""}
    </div>`;
  },

  awards(lines = [], comparison = [], { approval = false } = {}) {
    if (!lines.length) return "";
    return UI.card({ title: approval ? "Why this supplier was chosen" : "Supplier recommendation", body: lines.map((line) => {
      const current = comparison.find((row) => row.rfq_line_no === line.line_no);
      const explanation = line.explanation || current?.explanation;
      const selected = line.selected || [line.supplier_code];
      const name = (code) => explanation?.offers.find((offer) => offer.supplier_code === code)?.name || code;
      const recommended = explanation?.recommended.map(name).join(", ");
      return `<section class="why-award"><strong>${escapeHtml(line.description)}</strong>
        <div class="cell-muted">${escapeHtml(recommended ? `Recommended · ${recommended}` : "")}
          ${selected.length ? `<div>Selected · ${escapeHtml(selected.map(name).join(", "))}</div>` : ""}</div>
        ${explanation && (!line.explanation || line.recorded === false) ? '<div class="cell-muted">Reconstructed comparison</div>' : ""}
        ${(approval || line.overridden && explanation) && line.reason ? `<p>Award reason · ${escapeHtml(this.quoteWords(line.reason, explanation?.offers || current?.offers))}</p>` : ""}
        ${approval && line.approval_risks?.length ? `<ul class="why-context u-danger" aria-label="Risks in the chosen quote">${line.approval_risks.map((risk) => `<li>${escapeHtml(risk)}</li>`).join("")}</ul>` : ""}
        ${this.supplier(explanation) || this.render({ reasons: approval ? [] : [this.quoteWords(line.reason, current?.offers)], rule: ruleName(line.selection_rule) })}
      </section>`;
    }).join("") });
  },

  card(card) {
    if (!card) return "";
    return this.render({ title: "Recommendation evidence", recommendation: true, rows: card.why?.rows, rule: card.why?.rule });
  },
};
