const PriceVariance = {
  report: "#/budgets-period-close/prices",

  async read(register, no) {
    return API.getJSON(`/api/${register}/${encodeURIComponent(no)}/price-variance`).catch(() => null);
  },

  signed(amount) {
    const paise = DashKit.paise(amount);
    const sign = paise < 0n ? "−" : paise > 0n ? "+" : "";
    const absolute = String(amount).replace(/^[+-]/, "");
    return `${sign}${UI.money(absolute, !absolute.endsWith(".00"))}`;
  },

  className(amount) {
    const value = DashKit.paise(amount);
    return value > 0n ? "price-variance-over" : value < 0n ? "price-variance-under" : "";
  },

  basis(value, verb) {
    const perUnit = (price) => `${tidyMoney(`Rs ${formatQty(price)}`)}/${UI.unit(value.uom)}`;
    return `Standard price${value.version == null ? "" : ` v${value.version}`} ${perUnit(value.standard)}, ${verb} at ${perUnit(value.actual)}`;
  },

  figure(value, verb, description = "") {
    if (!value) return "—";
    const esc = escapeHtml;
    const basis = value.standard == null ? description : this.basis(value, verb);
    const pct = Number(value.pct);
    return `<span class="${this.className(value.amount)}"${basis ? ` title="${esc(basis)}"` : ""}>${esc(this.signed(value.amount))}${
      value.pct == null ? "" : ` (${pct > 0 ? "+" : ""}${esc(String(pct))}%)`}</span>`;
  },

  tile(data) {
    return { label: "Price variance this month", value: this.signed(data.amount),
      sub: plural(data.above, "line") + " above standard", href: this.report,
      tone: DashKit.paise(data.amount) > 0n ? "danger" : DashKit.paise(data.amount) < 0n ? "success" : "" };
  },

  monthlyLink(data) {
    if (!data?.has_data) return "";
    const { label, value, sub } = this.tile(data);
    return `<div class="card-body"><a href="${this.report}">${label} · <strong class="${this.className(data.amount)}">${escapeHtml(value)}</strong> (${escapeHtml(sub)})</a></div>`;
  },
};

const WorkspaceView = {
  esc(value) {
    return String(value ?? "").replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;").replace(/"/g, "&quot;");
  },

  SEVERITY: { high: "badge-rejected", medium: "badge-pending", low: "badge-approved" },
  NOTICE_TONES: { high: "tl-rejected", medium: "tl-waiting", low: "tl-approved" },

  // What the person does with each kind of item: one plain verb per row.
  VERBS: {
    drafts: "Submit", stock_shortfall_drafts: "Submit", returned: "Change", requests: "Review", orders: "Review", payment_runs: "Approve", releases: "Review",
    suppliers: "Review", variances: "Decide", rfq_sends: "Confirm", to_source: "Find suppliers", to_send: "Send",
    awards: "Decide", contracts_to_activate: "Activate",
    to_acknowledge: "Record", supplier_messages: "Read", to_receive: "Receive", inspections: "Inspect",
    to_invoice: "Enter invoice", blocked: "Fix", due: "Plan payment", restock: "Raise",
  },

  // What to suggest when nothing is waiting: the usual first move of each role.
  NEXT: {
    Requester: { text: "raise a request for something you need", label: "New request", link: "#/requisitions/new" },
    Planner: { text: "see where every plan line stands, from the ERP sync to the RFQ", label: "Open Plan tracker", link: "#/plan-tracker" },
    Buyer: { text: "check which stock is at its reorder point", label: "Check stock levels", link: "#/requisitions" },
    Store: { text: "receive goods when an order arrives", label: "Open goods receipt", link: "#/receiving" },
    AP: { text: "enter a supplier invoice", label: "Open invoices", link: "#/invoices" },
    Finance: { text: "plan the next payment run", label: "Open payments", link: "#/payments" },
    Approver: { text: "look at where the purchases in progress stand", label: "Open the control tower", link: "#/control-tower" },
    Admin: { text: "review the people, approval chains and policies", label: "Open Configuration", link: "#/configuration" },
  },

  href(link) {
    return this.esc(link || "#");
  },

  // A row's sub text is the server's words joined by " · ". A part that is only an amount ("₹ 1,890.00", or plain
  // "1,16,000.00" for a draft) goes in Value; an amount inside a sentence ("by up to ₹ 19.20 per unit") stays in the words.
  AMOUNT: /^(?:(?:₹|Rs\.?)\s?\d[\d,]*(?:\.\d{1,2})?|\d[\d,]*\.\d{2})$/,

  rowFacts(sub) {
    const parts = String(sub || "").split(" · ").map((p) => p.trim()).filter(Boolean);
    const at = parts.findIndex((p) => this.AMOUNT.test(p));
    if (at < 0) return { value: "", note: parts.join(" · ") };
    const value = UI.wholeMoney(parts[at].replace(/[^\d.]/g, ""));
    return { value, note: parts.filter((_, i) => i !== at).join(" · ") };
  },

  // `drafts` is the request-drafts key for a requester and the quote-drafts key for a buyer. Follow the link
  // the record really came from, never the shared key: a supplier reply opens an RFQ; only a request can be submitted.
  isReply(section) {
    if (section.key === "supplier_replies") return true;
    if (section.key !== "drafts") return false;
    return section.title === "Supplier replies to check"
      || (section.rows || []).some((row) => /^#\/rfqs\//.test(row.link || ""));
  },

  isRequestDraft(section, row) {
    return section.key === "drafts" && !this.isReply(section) && /^#\/requisitions\//.test(row.link || "");
  },

  // A supplier reply belongs to the RFQ stage, not to the request-draft stage that shares its key.
  stageOf(section) {
    if (section.key === "stock_shortfall_drafts") return workStage("drafts");
    return workStage(this.isReply(section) ? "rfq_award" : section.key);
  },

  // The Decisions inbox already calculates ages in working days. Until /api/workspace carries them on each row,
  // join by the record or its own link; a proposal id is used only for sections whose rows are proposals.
  ageIndex(decisions) {
    const byLink = new Map();
    const byRecord = new Map();
    const byProposal = new Map();
    const put = (map, key, age) => {
      if (key && Number.isFinite(age)) map.set(key, Math.max(age, map.get(key) ?? -1));
    };
    for (const item of (decisions && decisions.items) || []) {
      const age = Number(item.age_days);
      put(byLink, item.link, age);
      const record = String(item.record || "");
      put(byRecord, record, age);
      const proposal = record.replace(/^proposal\s+/, "");
      if (proposal !== record) put(byProposal, proposal, age);
    }
    return { byLink, byRecord, byProposal };
  },

  ageOf(section, row, ages) {
    const direct = Number(row.age_days ?? row.age);
    if (Number.isFinite(direct)) return direct;
    const id = String(row.id || "");
    const record = ages.byRecord.get(id);
    if (Number.isFinite(record)) return record;
    if (["payment_runs", "releases", "suppliers", "variances", "rfq_sends"].includes(section.key)) {
      const proposal = ages.byProposal.get(id);
      if (Number.isFinite(proposal)) return proposal;
    }
    // A list link ("#/payments", "#/rfqs") is not one record's age. Only follow a link that names a record.
    if (/^#\/[^/]+\/[^/]+/.test(row.link || "")) {
      const linked = ages.byLink.get(row.link);
      if (Number.isFinite(linked)) return linked;
    }
    return null;
  },

  /** Keep the subject or document number in the heading and the explanation in the row details. */
  rowLabel(section, row) {
    if (section.key === "releases") {
      const invoice = String(row.label || "").match(/\b(?:PI|INV)-[A-Z0-9-]+\b/)?.[0];
      return invoice ? `Release blocked invoice ${invoice}` : "Release blocked invoice";
    }
    if (!this.isReply(section)) return row.label;
    const [no, status] = String(row.label || "").split(": ");
    return status ? `Reply to ${no}` : row.label;
  },

  waitingText(age) {
    return age === 0 ? "Today" : plural(age, "working day");
  },

  /**
   * The Planner's home from the plan-to-RFQ tracker: the plan lines whose next step is on this person (by name), each
   * with the stage it waits at and a link to that record. Empty when nothing on the plan is theirs.
   */
  planSection(lines, dashboard = false) {
    const me = (typeof Auth !== "undefined" && Auth.me && Auth.me.display_name) || "";
    const waiting = (lines || []).filter((line) => line.state !== "done" && line.waiting_on && line.waiting_on === me);
    if (!waiting.length) return "";
    const shown = waiting.slice(0, 5);
    const rows = dashboard ? DashKit.workList({ rows: shown.map((line) => {
      const stage = (line.stages || []).find((stage) => stage.key === line.stage);
      return { record: line.plan_no, item: line.item_name || line.item_code, badge: line.stage_name,
        reason: [line.item_code, UI.quantity(line.qty, line.uom)].filter(Boolean).join(" "),
        due: line.need_by, dueLabel: "Need by", href: stage?.href || "#/plan-tracker", action: "Next", linkOnly: true };
    }) }) : shown.map((line) => {
      const stage = (line.stages || []).find((s) => s.key === line.stage) || {};
      return `<a class="todo-row" href="${this.href(stage.href || "#/plan-tracker")}">
        <span>${planStageBadge(line.stage, "waiting")} ${this.esc(line.plan_no)} · ${this.esc(line.item_code)}
          <span class="sub"> · ${this.esc(UI.quantity(line.qty, line.uom))}, due ${UI.date(line.need_by)} · ${this.esc(line.stage_name)}</span></span>
        <span class="go">Next ›</span></a>`;
    }).join("");
    return `
      <div class="todo-group">
        <div class="todo-head">
          <h2>Waiting for you on the plan <span class="todo-count">${waiting.length}</span></h2>
          <a class="btn btn-sm" href="#/plan-tracker">See all</a>
        </div>
        ${rows}
        ${waiting.length > 5 ? `<div class="todo-more">and ${plural(waiting.length - 5, "line")} more</div>` : ""}
      </div>`;
  },

  async restockCards(host) {
    try {
      const response = await API.getJSON("/api/ai/cards/reorder");
      const items = WorkRecommendations.unique(response.items, (card) =>
        JSON.stringify([card.item, card.location, WorkRecommendations.factKey(card.facts)]))
        .slice(0, WorkRecommendations.dashboardLimit);
      if (!host.isConnected || !items.length) return;
      host.innerHTML = UI.recommendationBlock({ title: "Reorder recommendations", count: items.length, body: items.map((card) => {
        const evidence = card.facts.map((fact) => [fact.label, fact.value == null ?
          (/reorder point/i.test(fact.label) ? "No reorder point is set for this item at this location" : "No figure recorded") :
          this.esc(`${fact.value}${fact.unit ? ` ${fact.unit}` : ""}`)]);
        const track = card.href ? `<p>${UI.documentNumber(card.order_no || card.request_no, { href: card.href })}</p>` : "";
        return `<div data-restock-card="${this.esc(card.id)}">${UI.aiCard({
          title: `${card.item} · ${card.location}`,
          label: "",
          text: UI.documentText(UI.displayText(card.order_no ? "Autopilot ordered this" : card.request_no ? "Restock request ready" : card.advice,
            { wholeMoney: true })),
          evidence: track + (evidence.length ? `<details><summary>Stock and demand</summary>${UI.facts(evidence)}</details>` : ""),
          acceptId: card.can_accept ? `restock-create-${card.id}` : "",
          acceptLabel: "Create request",
          dismissId: card.can_accept ? `restock-dismiss-${card.id}` : "",
        })}</div>`;
      }).join("") });
      items.filter((card) => card.can_accept).forEach((card) => {
        const wrap = host.querySelector(`[data-restock-card="${card.id}"]`);
        const accept = wrap.querySelector(`#restock-create-${card.id}`);
        const dismiss = wrap.querySelector(`#restock-dismiss-${card.id}`);
        accept.onclick = () => this.decideRestock(host, wrap, card, "accept");
        dismiss.onclick = () => this.decideRestock(host, wrap, card, "dismiss");
      });
    } catch (error) {
      if (host.isConnected && error.status !== 403) host.innerHTML = UI.errorState({
        title: "Restock recommendations could not load", text: "Reload the dashboard to try again.",
      });
    }
  },

  async decideRestock(host, wrap, card, action) {
    const buttons = [...wrap.querySelectorAll("button")];
    const retryKey = `restock-${action}-${card.id}-${card.revision}`;
    buttons.forEach((button) => { button.disabled = true; });
    wrap.setAttribute("aria-busy", "true");
    try {
      const path = `/api/ai/cards/${card.id}/decide`;
      const response = await Auth.fetch(path, {
        method: "POST",
        headers: { "Content-Type": "application/json", "Idempotency-Key": retryKey },
        body: JSON.stringify({ revision: card.revision, action }),
      });
      if (!response.ok) throw await API.failure(path, response);
      const result = await response.json();
      UI.actionToast({ outcome: result.result_ref ? "created as a draft" : "Restock recommendation dismissed",
        number: result.result_ref, href: result.href });
      wrap.remove();
      const remaining = host.querySelectorAll("[data-restock-card]").length;
      if (!remaining) host.remove();
      else host.querySelector(".card-sub").textContent = `${remaining} new`;
    } catch (error) {
      UI.toast(error.detail || "The recommendation could not be updated. Try again.", "error");
    } finally {
      wrap.removeAttribute("aria-busy");
      buttons.forEach((button) => { button.disabled = false; });
    }
  },

  async mount(container, { heading = true, dashboard = false } = {}) {
    if (!container) return;
    container.innerHTML = `${heading ? `<h2 class="section-title">My Work</h2>` : ""}${UI.loadingState(4, "Loading what waits on you…")}`;
    try {
      const [w, decisions] = await Promise.all([
        API.getJSON("/api/workspace"),
        API.getJSON("/api/decisions").catch(() => null),
      ]);
      if (!document.body.contains(container)) return; // the person has gone to another page
      const planLines = (w.roles || []).includes("Planner")
        ? await API.getJSON("/api/trace/plan").then((d) => d.lines || []).catch(() => [])
        : [];
      if (!document.body.contains(container)) return;
      const requestTitles = new Map();
      // a draft the person must submit is work waiting on them, even when the workspace's own read missed it
      if ((w.roles || []).includes("Requester")) {
        const mine = await API.getJSON("/api/requisitions").catch(() => []);
        if (!document.body.contains(container)) return;
        for (const row of mine || []) requestTitles.set(row.id, row.title);
        const sections = (w.sections || []).slice();
        const drafts = sections.find((s) => s.key === "drafts" && !this.isReply(s));
        const seen = new Set(sections.flatMap((s) => s.rows.map((r) => String(r.id))));
        const extra = (mine || []).filter((r) => r.status === "draft" && r.mine && !seen.has(String(r.id)));
        if (drafts || extra.length) {
          const target = drafts || { key: "drafts", title: "Drafts to submit", link: "#/requisitions", count: 0, rows: [] };
          target.title = "Drafts to submit";
          target.count += extra.length;
          target.rows = target.rows.concat(extra.map((r) => ({ id: r.id, label: r.id, sub: r.amount === null || r.amount === undefined ? "" : `₹ ${r.amount}`, link: `#/requisitions/${r.id}`, submit: true })));
          if (!drafts) sections.unshift(target);
        }
        w.sections = sections;
      }
      const viewing = (w.roles || []).join() === "Admin" && !!w.flow; // the administrator only watches
      const open = (w.sections || []).filter((s) => s.count > 0);
      const total = open.reduce((n, s) => n + s.count, 0);
      const ages = this.ageIndex(decisions);
      const verbFor = (s) => viewing ? "View" : this.isReply(s) ? "Check" : this.VERBS[s.key] || "Open";

      // 1. Next up: the first kind of work waiting, one primary action
      const first = open.find((s) => s.rows.length);
      const firstFacts = first ? this.rowFacts(first.rows[0].sub) : { value: "", note: "" };
      const firstNote = firstFacts.value || firstFacts.note;
      const step = !viewing && first ? `
        <div class="cx-step">
          <div class="cx-step-body">
            <div class="cx-eyebrow">Next up · ${this.esc(plural(total, "thing"))} waiting for you</div>
            <div class="cx-step-title"><strong>${this.esc(first.title)}</strong><span>${this.esc(plural(first.count, "item"))} waiting</span></div>
            <div class="cx-step-sub">Start with ${this.esc(this.rowLabel(first, first.rows[0]))}${firstNote ? ` · ${this.esc(firstNote)}` : ""}</div>
          </div>
          <div class="cx-step-actions">
            <a class="btn" href="${this.href(first.link)}">See all</a>
            <a class="btn btn-primary" href="${this.href(first.rows[0].link)}">${this.esc(verbFor(first))}<i class="ti ti-arrow-right" aria-hidden="true"></i></a>
          </div>
        </div>` : "";

      // 2. One KPI card per kind of waiting work (at most four)
      const kpis = open.length ? `<div class="cx-kpis">${open.slice(0, 4).map((s, i) => `
        <a class="cx-kpi${i === 0 ? " is-attention" : ""}" href="${this.href(s.link)}">
          <span class="cx-kpi-label">${this.esc(s.title)}</span>
          <span class="cx-kpi-value">${this.esc(s.count)}</span>
          <span class="cx-kpi-sub">${this.esc(this.stageOf(s) ? this.stageOf(s).name : "Waiting")}</span>
          <span class="cx-kpi-link">Open →</span>
        </a>`).join("")}</div>` : "";

      // 3. My tasks: every waiting row in one table, with its inline action
      const rows = open.flatMap((s) => s.rows.map((r) => ({ s, r })));
      const rowAction = (s, r) => !viewing && this.isRequestDraft(s, r)
        ? `<button type="button" class="btn btn-sm draft-submit" data-no="${this.esc(r.id)}">Submit</button><span class="u-danger u-text-sm" role="status"></span>`
        : `<a class="btn btn-sm${dashboard ? " btn-ghost" : ""}" href="${this.href(r.link)}">${this.esc(verbFor(s))}</a>`;
      const taskRows = rows.map(({ s, r }) => {
        const { value, note } = this.rowFacts(r.sub);
        const age = this.ageOf(s, r, ages);
        const waiting = age === null ? '<span class="muted">—</span>'
          : age >= 3
            ? `<span class="u-danger u-strong">${this.esc(this.waitingText(age))}</span>`
            : this.esc(this.waitingText(age));
        return `<tr>
          <td class="cx-type">${stageChip(this.stageOf(s), "waiting") || this.esc(s.title)}</td>
          <td class="cx-task-title"><a href="${this.href(r.link)}">${UI.recordLabel(requestTitles.get(r.id) || this.rowLabel(s, r), r.id,
            [s.title, this.isReply(s) && String(r.label || "").split(": ")[1], note].filter(Boolean).join(" · "))}</a></td>
          <td class="num cx-task-value">${this.esc(value || "—")}</td>
          <td class="num">${waiting}</td>
          <td class="cx-act">${rowAction(s, r)}</td>
        </tr>`;
      }).join("");
      const more = open.reduce((n, s) => n + Math.max(0, s.count - s.rows.length), 0);
      const tasks = rows.length ? `
        <div class="cx-section">
          <div class="cx-section-head"><h2>${viewing ? "Everything in the flow" : "My tasks"}</h2><span class="cx-count">${this.esc(total)}</span><span class="cx-spacer"></span>${decisions && Number(decisions.total) > 0 ? `<a class="btn btn-sm" href="#/decisions">All decisions</a>` : ""}</div>
          <div class="cx-section-body flush"><table class="cx-table" data-workspace-tasks>
            <thead><tr><th>Stage</th><th>Item</th><th class="num">Value</th><th class="num">Waiting</th><th></th></tr></thead>
            <tbody>${taskRows}</tbody></table></div>
          ${more ? `<div class="todo-more">and ${this.esc(more)} more: open a card above for its full list</div>` : ""}
        </div>` : "";

      // 4. Notices are information, not another task table; the plan's own work stays a separate collapsible.
      const noticeRows = (w.alerts || []).map((a) => `<li class="${this.NOTICE_TONES[a.severity] || ""}">
        <div class="tl-head"><div><span class="badge ${this.SEVERITY[a.severity] || ""}">${this.esc(a.severity)}</span> <a class="tl-who" href="${this.href(a.link)}">${this.esc(a.title)}</a></div><time class="cell-muted" datetime="${this.esc(a.since)}">${this.esc(UI.date(a.since))}</time></div>
        <div class="tl-meta">${this.esc(a.detail)}</div>
      </li>`).join("");
      const noticeBody = `<div class="cx-section-body"><ul class="timeline">${noticeRows}</ul></div>`;
      const notices = noticeRows ? `
        <div class="cx-section">
          <div class="cx-section-head"><h2>Notifications</h2><span class="cx-count">${this.esc(w.alerts.length)}</span><span class="cx-spacer"></span><span class="cell-muted">Nothing here needs a click</span></div>
          ${noticeBody}</div>` : "";
      const planHtml = this.planSection(planLines, dashboard);
      const plan = planHtml ? `<details class="cx-collapse" open><summary>Plan lines waiting for you<span class="cx-show">Show</span></summary><div class="cx-collapse-body">${planHtml}</div></details>` : "";

      const role = (w.roles || [])[0];
      const next = this.NEXT[role];
      const empty = !rows.length && !notices && !plan
        ? `<div class="cx-step"><div class="cx-step-body"><div class="cx-eyebrow">All clear</div><div class="cx-step-title"><strong>Nothing is waiting for you</strong></div>${next ? `<div class="cx-step-sub">When you have a moment: ${this.esc(next.text)}.</div>` : ""}</div>${next ? `<div class="cx-step-actions"><a class="btn btn-primary" href="${this.href(next.link)}">${this.esc(next.label)}</a></div>` : ""}</div>`
        : "";
      const strip = w.flow
        ? `<div class="flow-steps">${w.flow.map((f, i) => `<a class="flow-step${f.count ? " has" : ""}" href="${this.href(f.link)}"><span class="n">${this.esc(f.count)}</span><span class="t">${i + 1}. ${this.esc(f.title)}</span></a>`).join("")}</div>`
        : "";
      const title = heading ? `<h2 class="section-title">${viewing ? "Everything in the flow" : "My work"}</h2>` : "";
      if (dashboard) {
        container.classList.add("dash-kit", "dashboard-stack");
        const work = DashKit.workList({ empty: "No work waiting", preview: true, showReason: true, rows: rows.map(({ s, r }, index) => {
            const { value, note } = this.rowFacts(r.sub);
            const age = this.ageOf(s, r, ages);
            const href = this.href(r.link);
            const decision = (decisions?.items || []).find((item) => item.record === r.id || item.link === href);
            const reply = this.isReply(s);
            const [rfq, replyStatus] = reply ? String(r.label || "").split(": ") : [];
            const record = UI.documentInfo(rfq) ? rfq : r.id;
            const item = decision?.doc?.lines?.[0]?.name || decision?.doc?.title || requestTitles.get(r.id) ||
              (reply ? "Supplier reply" : String(this.rowLabel(s, r) || "").replace(/^Submit (?=(?:REQ|PR)-)/, ""));
            return { record, item, badge: s.title, reason: [replyStatus, note].filter(Boolean).join(" · "),
              counterparty: decision?.doc?.supplier, amount: value, href,
              due: r.due || r.need_by || r.due_date || decision?.due, dueLabel: !r.due && r.need_by ? "Need by" : "Due",
              today: w.as_of, time: age == null ? "" : this.waitingText(age), tone: "warning", action: verbFor(s), primary: index === 0,
              decisionId: decision?.identity || (decision ? r.id : ""),
              actionHtml: !viewing && this.isRequestDraft(s, r) ? `<div class="dash-row-action">${rowAction(s, r)}</div>` : "",
            };
          }) });
        const figures = open.map((s) => ({ label: s.title, value: s.count, href: this.href(s.link) }));
        const workSection = DashKit.section({
          title: "Needs you now", info: plural(total, "item"), emphasis: true,
          controls: decisions && Number(decisions.total) > 0 ? '<a class="btn btn-sm" href="#/decisions">All decisions</a>' : "",
          body: `<div class="dash-kit" data-workspace-table>${work}</div>`,
        });
        container.innerHTML = `${figures.length ? DashKit.figures(figures, "Key figures") : ""}
          <div class="suite-buyer-columns">${workSection}<div class="suite-buyer-side"><div data-dashboard-recommendations></div></div></div>
          ${DashKit.secondary("flow", "Procurement flow", strip)}
          ${DashKit.secondary("plan", "Plan lines waiting for you", planHtml)}
          ${noticeRows ? DashKit.section({ title: "Notifications", info: `${plural(w.alerts.length, "notification")} · Nothing here needs a click`,
            secondary: "notifications", body: noticeBody }) : ""}
          ${DecisionsView.canReadHistory() ? '<div data-workspace-history></div>' : ""}`;
        container.onclick = (event) => DashKit.preview(event, container);
        const history = container.querySelector("[data-workspace-history]");
        if (history) {
          history.innerHTML = DashKit.section({ title: "My decisions", secondary: "history", body: "<div data-decided-dashboard></div>" });
          const update = () => void DecisionsView.mountHistory(history.querySelector("[data-decided-dashboard]"), { compact: true });
          const events = new AbortController();
          container.historyEvents?.abort();
          container.historyEvents = events;
          container.addEventListener("decisionchanged", update, { signal: events.signal });
          update();
        }
      } else {
        container.innerHTML = `${strip}${title}${step}${empty}${kpis}${tasks}${plan}${notices}`;
      }
      container.querySelectorAll(".draft-submit").forEach((btn) => btn.addEventListener("click", async () => {
        const no = btn.dataset.no;
        const note = btn.nextElementSibling;
        btn.disabled = true;
        if (note) note.textContent = "";
        let res;
        try {
          res = await API.postJSON(`/api/requisitions/${encodeURIComponent(no)}/submit`, {});
        } catch {
          res = { ok: false, data: {} };
        } finally {
          btn.disabled = false;
        }
        if (!res.ok) {
          if (note) note.textContent = (res.data && typeof res.data.detail === "string" && res.data.detail) || "The request was not submitted. Try again.";
          return;
        }
        if (res.data.status === "held") {
          UI.actionToast({ number: no, outcome: "Held", detail: res.data.reason, kind: "warning",
            href: `#/requisitions/${encodeURIComponent(no)}` });
          await this.mount(container, { heading, dashboard });
          return;
        }
        UI.actionToast({ number: no, outcome: "submitted", next: res.data.next,
          detail: res.data.next ? "" : "Open the request to see its current stage",
          href: Auth.can("track.view") ? TrackView.href(no) : `#/requisitions/${encodeURIComponent(no)}` });
        await this.mount(container, { heading, dashboard });
      }));
    } catch (error) {
      if (document.body.contains(container)) container.innerHTML = `${heading ? `<h2 class="section-title">My Work</h2>` : ""}${error && error.status === 403 ? UI.noAccess({ what: "your work" }) : UI.errorState({ title: "Your work could not load", text: "Reload the page; if it still fails, tell your administrator." })}`;
    }
  },
};

/** The home page: the person's own work (the dashboard's figures are at #/dashboard). */
const WorkspacePage = {
  render(container, { dashboard = false } = {}) {
    const header = dashboard ? DashKit.homeHeader(WorkViews.active() || "work", businessToday())
      : '<div class="page-header"><h1>My Work</h1></div>';
    container.innerHTML = `${header}<div id="myWorkPane"></div>`;
    return WorkspaceView.mount(document.getElementById("myWorkPane"), { heading: false, dashboard });
  },
};

/** The shared home for a login with more than one work role. */
const WorkspaceHome = {
  link(route, id = "", params = {}) {
    const query = new URLSearchParams(params);
    return `#/${route}${id ? `/${encodeURIComponent(id)}` : ""}${query.size ? `?${query}` : ""}`;
  },

  async tile(key, label, info, next, task, {
    href, value = (rows) => rows.length, bad = (rows) => rows.length > 0,
  } = {}) {
    const base = { key, label, info, href: href || this.link("dashboard", "", { queue: key }) };
    try {
      const rows = await task();
      const attention = bad(rows);
      return { ...base, rows, value: value(rows), tone: attention ? "danger" : "", sub: attention ? next : "" };
    } catch (error) {
      return { ...base, rows: [], value: "Unavailable", sub: "Open the list to retry", error };
    }
  },

  sectionRows(sections, key, action) {
    return sections.filter((section) => section.key === key).flatMap((section) => section.rows.map((row) => {
      const { value, note } = WorkspaceView.rowFacts(row.sub);
      const reply = WorkspaceView.isReply(section);
      return { record: reply ? row.link.split("/").at(-1) : row.id, item: WorkspaceView.rowLabel(section, row),
        badge: section.title, amount: value, reason: note, since: row.since, href: row.link, action };
    }));
  },

  decisionRows(items) {
    return items.map((item) => ({
      record: item.supplier_code || item.record, item: item.title || (item.kind === "invoice.release_block" ? "Release blocked invoice" : item.what),
      counterparty: item.supplier_name, reason: item.detail, badge: item.kind_label, since: item.since,
      due: item.due, ageDays: item.age_days,
      amount: item.value == null ? "" : UI.money(item.value, (DashKit.paise(item.value) ?? 0n) % 100n !== 0n), value: item.value,
      href: item.link, action: { "contract.activate": "Activate contract", store_check: "Confirm stock check" }[item.kind] || "Review",
      decisionId: item.identity, proposalId: item.proposal_id, linkOnly: item.kind === "contract.activate",
    }));
  },

  async managerTiles({ get, tile, link, approvalRows, monthlyPPV }) {
    const paise = (value) => DashKit.paise(value) ?? 0n;
    const [approvals, cases, deliveries, budgets] = await Promise.all([
      tile("approvals", "Waiting for my approval", "Decisions waiting for you and the total of their known values.",
        "Review the oldest approval", async () => approvalRows, {
          value: (rows) => {
            const amounts = rows.map((row) => paise(row.value)).filter((amount) => amount !== 0n);
            if (!amounts.length) return rows.length;
            const total = amounts.reduce((sum, amount) => sum + amount, 0n);
            const digits = (total < 0n ? -total : total).toString().padStart(3, "0");
            const rupees = `${total < 0n ? "-" : ""}${digits.slice(0, -2)}.${digits.slice(-2)}`;
            return `${rows.length} · ${UI.money(rupees, total % 100n !== 0n)}`;
          },
          bad: () => false,
        }),
      tile("aged-cases", "Cases stuck over 7 working days", "Open cases you can see that have waited more than seven working days.",
        "Review the oldest cases", async () => {
          const { rows } = await get("/api/exceptions");
          const seen = new Set();
          return rows.filter((row) => {
            if (!(row.age_days > 7)) return false;
            const key = row.task_id ?? `${row.kind}:${row.ref}`;
            if (seen.has(key)) return false;
            seen.add(key);
            return true;
          }).map((row) => ({ record: row.ref, reason: row.reason, badge: row.kind_title, since: row.since,
            due: row.case?.due_at, href: row.link, action: "Review case" }));
        }),
      tile("delivery-risks", "Deliveries at risk", "Open orders with overdue goods or supply expected after it is needed.",
        "Review deliveries", async () => (await get("/api/workspace/delivery-risks")).map((row) => ({
          record: row.no, item: row.supplier, reason: row.reason,
          href: link("purchase-orders", row.no), action: "Open order",
        }))),
      get("/api/workspace/monthly-budget").catch((error) => ({ error })),
    ]);
    const oldest = Math.max(0, ...approvalRows.map((row) => row.ageDays || 0));
    if (approvalRows.length) approvals.sub = oldest ? `Oldest: ${plural(oldest, "working day")}` : "Oldest: today";
    const hasBudget = budgets.rows?.some((row) => paise(row.budget) > 0n);
    if (!hasBudget && monthlyPPV?.has_data) {
      return { tiles: [approvals, cases, deliveries, { ...PriceVariance.tile(monthlyPPV), key: "ppv", rows: [] }] };
    }
    const warn = budgets.warn_pct || "90"; // the company's one warning share (budget_warn_pct)
    const share = BigInt(Math.round(Number(warn) * 100));
    const over = await tile("budget", `Budgets above ${warn}%`, `Current-month budgets with posted spend above ${warn}% of the limit.`,
      "Review budgets", async () => {
        if (budgets.error) throw budgets.error;
        return budgets.rows.filter((row) => paise(row.budget) > 0n && paise(row.spent) * 10000n > paise(row.budget) * share)
          .map((row) => ({ record: row.gl_code, item: UI.placeName(row.location), reason: row.cost_centre_code,
            amount: `${UI.money(row.spent, true)} of ${UI.money(row.budget, true)}`,
            href: Auth.can("budget.view") ? link("budgets-period-close/budgets") : "", action: "Open budgets" }));
      });
    if (!budgets.error && !hasBudget) over.sub = "No budget set";
    return { tiles: [approvals, cases, deliveries, over] };
  },

  workRows(sections, decisions, exceptions, model) {
    const actions = {
      drafts: "Submit request", stock_shortfall_drafts: "Submit request", returned: "Update request",
      supplier_replies: "Check supplier reply", supplier_messages: "Read supplier message",
      to_send: "Send order", to_invoice: "Enter invoice",
    };
    const plain = Object.entries(actions).flatMap(([key, action]) => {
      if (key !== "drafts") return this.sectionRows(sections, key, action);
      return this.sectionRows(sections.filter((section) => !WorkspaceView.isReply(section)), key, action)
        .concat(this.sectionRows(sections.filter((section) => WorkspaceView.isReply(section)), key, "Check supplier reply"));
    });
    const proposalIds = new Set(decisions.map((row) => row.proposalId).filter(Boolean).map(String));
    const cases = exceptions.filter((row) => row.kind !== "proposal" || !proposalIds.has(row.ref.replace(/^proposal\s+/i, "")))
      .map((row) => ({ record: row.ref, item: row.title, reason: UI.displayText(row.reason), badge: row.kind_title,
        since: row.since, due: row.case?.due_at, href: row.link, action: row.next_step || "Review case" }));
    const items = [
      ...decisions, ...(model.pending || []),
      ...model.tiles.flatMap((tile) => tile.rows.filter((row) => row.pending)),
      ...plain, ...cases,
    ];
    const unique = new Map();
    for (const item of items) {
      const key = item.decisionId || item.href + ":" + item.record;
      if (unique.has(key)) continue;
      if (!item.decisionId && decisions.some((row) => row.record === item.record && row.href === item.href)) continue;
      unique.set(key, item);
    }
    const at = (value) => Date.parse(value?.length === 10 ? value + "T00:00:00+05:30" : value) || Infinity;
    return [...unique.values()].sort((a, b) =>
      at(a.since) - at(b.since)
      || String(a.record).localeCompare(String(b.record), "en", { numeric: true }));
  },

  async render(container, profile, queue) {
    const host = document.createElement("div");
    host.className = "dash-kit dashboard-stack role-dashboard";
    container.replaceChildren(host);
    host.innerHTML = UI.loadingState(4, "Loading your work…");
    const reads = new Map();
    const failures = new Set();
    const get = (path) => {
      if (!reads.has(path)) reads.set(path, API.getJSON(path));
      return reads.get(path);
    };
    const read = (path, fallback) => get(path).catch((error) => {
      failures.add(error);
      return fallback;
    });
    const fullWorkspace = "/api/workspace?full=true";
    const [workspace, inbox, cases] = await Promise.all([
      read(fullWorkspace, { sections: [] }),
      DashKit.approvals({ getJSON: (path) => path === "/api/payment-runs?mine=true"
        && !Auth.can("payment.approve") ? Promise.resolve([]) : get(path === "/api/workspace" ? fullWorkspace : path) }),
      read("/api/exceptions?mine=true", { rows: [] }),
    ]);
    if (!host.isConnected) return;
    if (inbox.error) failures.add(inbox.error);
    const today = workspace.as_of || inbox.as_of || businessToday();
    const week = new Date(today + "T00:00:00Z");
    week.setUTCDate(week.getUTCDate() - (week.getUTCDay() + 6) % 7);
    const weekStart = week.toISOString().slice(0, 10);
    week.setUTCDate(week.getUTCDate() + 6);
    const weekEnd = week.toISOString().slice(0, 10);
    const decisions = this.decisionRows(inbox.items);
    const modelFor = { operations: window.OperationsHome, buyer: window.BuyerHome,
      manager: this.managerTiles.bind(this), finance: window.FinanceHome };
    const approvalRows = decisions.filter((_, i) => !["store_check", "service_confirmation", "supplier.check", "rfq.send"].includes(inbox.items[i].kind));
    const options = {
      get, read, tile: this.tile.bind(this), link: this.link, today, weekStart, weekEnd,
      section: (key, action) => this.sectionRows(workspace.sections, key, action),
      approvalRows, exceptions: cases.rows, monthlyPPV: workspace.monthly_ppv,
      inScope: (rights, location, department) => rights.some((right) =>
        (workspace.scopes?.[right] || []).some((scope) => (!scope.location || scope.location === location)
          && (!scope.department || !department || scope.department === department))),
    };
    const model = modelFor[profile] ? await modelFor[profile](options) : { tiles: [] };
    if (!host.isConnected) return;
    const work = this.workRows(workspace.sections, decisions, cases.rows, model);
    const selected = model.tiles.find((tile) => tile.key === queue);
    const rows = (items) => items.map((row) => ({ ...row, linkOnly: !row.decisionId || row.linkOnly,
      time: row.since ? UI.date(row.since) : "" }));
    if (selected) {
      host.innerHTML = UI.backLink("#/dashboard", "Dashboard") + UI.pageHeader({ title: selected.label }) + DashKit.section({
        title: selected.info, body: DashKit.workList({ rows: rows(selected.rows), error: selected.error, empty: "No matching records" }),
      });
    } else {
      const ppvSlot = profile === "finance" ? "payment-runs" : null;
      const figures = model.tiles.map((tile) => DashKit.tile(workspace.monthly_ppv?.has_data && tile.key === ppvSlot
        ? PriceVariance.tile(workspace.monthly_ppv) : tile));
      const needsYouNow = DashKit.section({
        title: "Needs you now", info: plural(work.length, "action"), emphasis: true,
        body: `<div data-workspace-table>${DashKit.workList({ rows: rows(work), error: failures.values().next().value,
          empty: "No work waiting", showReason: true })}</div>`,
      });
      host.innerHTML = DashKit.homeHeader(profile, today) + DashKit.figures(figures, "Key figures") +
        `<div class="suite-buyer-columns">${needsYouNow}<div class="suite-buyer-side"><div data-dashboard-recommendations></div></div></div>`;
      WorkRecommendations.attachDashboard(host);
    }
    host.onclick = (event) => DashKit.preview(event, host, { decisions: inbox.items,
      onDecision: () => void this.render(container, profile, queue) });
  },
};

