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
    Planner: { text: "see where every plan line stands, from the ERP sync to the RFQ", label: "Open plan to RFQ", link: "#/plan-tracker" },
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

  /** A supplier's reply row: the server's label is "RFQ-x: needs person"; say it as a reply to open. */
  rowLabel(section, row) {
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
        reason: [line.item_code, line.qty, line.uom].filter(Boolean).join(" "),
        due: line.need_by, dueLabel: "Need by", href: stage?.href || "#/plan-tracker", action: "Next", linkOnly: true };
    }) }) : shown.map((line) => {
      const stage = (line.stages || []).find((s) => s.key === line.stage) || {};
      return `<a class="todo-row" href="${this.href(stage.href || "#/plan-tracker")}">
        <span>${planStageBadge(line.stage, "waiting")} ${this.esc(line.plan_no)} · ${this.esc(line.item_code)}
          <span class="sub"> · ${this.esc(line.qty)} ${this.esc(line.uom)}, due ${UI.date(line.need_by)} · ${this.esc(line.stage_name)}</span></span>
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
        const drafts = sections.find((s) => s.key === "drafts");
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
        const work = DashKit.workList({ empty: "No work waiting", preview: true, rows: rows.map(({ s, r }, index) => {
            const { value, note } = this.rowFacts(r.sub);
            const age = this.ageOf(s, r, ages);
            const href = this.href(r.link);
            const decision = (decisions?.items || []).find((item) => item.record === r.id || item.link === href);
            const reply = this.isReply(s);
            const [rfq, replyStatus] = reply ? String(r.label || "").split(": ") : [];
            const record = UI.documentInfo(rfq) ? rfq : r.id;
            const item = decision?.doc?.lines?.[0]?.name || decision?.doc?.title || requestTitles.get(r.id) ||
              (reply ? "Supplier reply" : String(r.label || "").replace(/^Submit (?=REQ-)/, ""));
            return { record, item, badge: s.title, reason: [replyStatus, note].filter(Boolean).join(" · "),
              counterparty: decision?.doc?.supplier, amount: value, href,
              due: r.due || r.need_by || r.due_date || decision?.due, dueLabel: !r.due && r.need_by ? "Need by" : "Due",
              today: w.as_of, time: age == null ? "" : this.waitingText(age), tone: "warning", action: verbFor(s), primary: index === 0,
              decisionId: decision?.identity || (decision ? r.id : ""),
              actionHtml: !viewing && this.isRequestDraft(s, r) ? `<div class="dash-row-action">${rowAction(s, r)}</div>` : "",
            };
          }) });
        const figures = open.map((s) => ({ label: s.title, value: s.count, href: this.href(s.link) }));
        container.innerHTML = `${figures.length ? DashKit.figures(figures, "Key figures") : ""}${DashKit.section({
          title: "Needs you now", info: plural(total, "item"), emphasis: true,
          controls: decisions && Number(decisions.total) > 0 ? '<a class="btn btn-sm" href="#/decisions">All decisions</a>' : "",
          body: `<div class="dash-kit" data-workspace-table>${work}</div>`,
        })}${DashKit.secondary("flow", "Procurement flow", strip)}
          ${DashKit.secondary("plan", "Plan lines waiting for you", planHtml)}
          ${noticeRows ? DashKit.section({ title: "Notifications", info: `${plural(w.alerts.length, "notification")} · Nothing here needs a click`,
            secondary: "notifications", body: noticeBody }) : ""}
          ${DecisionsView.canReadHistory() ? '<div data-workspace-history></div>' : ""}`;
        container.onclick = (event) => DashKit.preview(event, container);
        const history = container.querySelector("[data-workspace-history]");
        if (history) {
          history.innerHTML = DashKit.section({ title: "Decided by me", secondary: "history", body: "<div data-decided-dashboard></div>" });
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
    container.innerHTML = `
      <div class="page-header">
        <h1>${dashboard ? "Dashboard" : "My Work"}</h1>
      </div>
      <div id="myWorkPane"></div>`;
    return WorkspaceView.mount(document.getElementById("myWorkPane"), { heading: false, dashboard });
  },
};

