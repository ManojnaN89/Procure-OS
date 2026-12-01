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
    Admin: { text: "review the people, approval chains and policies", label: "Open Admin", link: "/admin/" },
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
    const value = UI.money(Number(parts[at].replace(/[^\d.]/g, "")));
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
  planSection(lines) {
    const me = (typeof Auth !== "undefined" && Auth.me && Auth.me.display_name) || "";
    const waiting = (lines || []).filter((line) => line.state !== "done" && line.waiting_on && line.waiting_on === me);
    if (!waiting.length) return "";
    const rows = waiting.slice(0, 5).map((line) => {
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
      // a draft the person must submit is work waiting on them, even when the workspace's own read missed it
      if ((w.roles || []).includes("Requester")) {
        const mine = await API.getJSON("/api/requisitions").catch(() => []);
        if (!document.body.contains(container)) return;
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
          <td><a href="${this.href(r.link)}">${this.esc(this.rowLabel(s, r))}</a><span class="cx-item-sub">${this.esc(s.title)}${this.isReply(s) ? ` · ${this.esc(String(r.label || "").split(": ")[1] || "")}` : ""}${note ? ` · ${this.esc(note)}` : ""}</span></td>
          <td class="num">${this.esc(value)}</td>
          <td class="num">${waiting}</td>
          <td class="cx-act">${rowAction(s, r)}</td>
        </tr>`;
      }).join("");
      const more = open.reduce((n, s) => n + Math.max(0, s.count - s.rows.length), 0);
      const tasks = rows.length ? `
        <div class="cx-section">
          <div class="cx-section-head"><h2>${viewing ? "Everything in the flow" : "My tasks"}</h2><span class="cx-count">${this.esc(total)}</span><span class="cx-spacer"></span>${decisions && Number(decisions.total) > 0 ? `<a class="btn btn-sm" href="#/decisions">All decisions</a>` : ""}</div>
          <div class="cx-section-body flush"><table class="cx-table">
            <thead><tr><th>Stage</th><th>Item</th><th class="num">Value</th><th class="num">Waiting</th><th></th></tr></thead>
            <tbody>${taskRows}</tbody></table></div>
          ${more ? `<div class="todo-more">and ${this.esc(more)} more: open a card above for its full list</div>` : ""}
        </div>` : "";

      // 4. Notices are information, not another task table; the plan's own work stays a separate collapsible.
      const notices = (w.alerts || []).length ? `
        <div class="cx-section">
          <div class="cx-section-head"><h2>Notifications</h2><span class="cx-count">${this.esc(w.alerts.length)}</span><span class="cx-spacer"></span><span class="cell-muted">Nothing here needs a click</span></div>
          <div class="cx-section-body"><ul class="timeline">${w.alerts.map((a) => `<li class="${this.NOTICE_TONES[a.severity] || ""}">
            <div class="tl-head"><div><span class="badge ${this.SEVERITY[a.severity] || ""}">${this.esc(a.severity)}</span> <a class="tl-who" href="${this.href(a.link)}">${this.esc(a.title)}</a></div><time class="cell-muted" datetime="${this.esc(a.since)}">${this.esc(UI.date(a.since))}</time></div>
            <div class="tl-meta">${this.esc(a.detail)}</div>
          </li>`).join("")}</ul></div>
        </div>` : "";
      const planHtml = this.planSection(planLines);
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
        const columns = [
          { key: "document", label: "Item" }, { key: "status", label: "Status", width: 175 },
          { key: "amount", label: "Value", width: 125, numeric: true }, { key: "age", label: "Waiting", width: 126 },
          { key: "actions", label: "", width: 105, sort: false },
        ];
        const table = UI.dataTable({ label: "Needs you now", columns, minWidth: 705, open: true,
          empty: "No work waiting", emptyActions: next ? `<a class="btn" href="${this.href(next.link)}">${this.esc(next.label)}</a>` : "",
          rows: rows.map(({ s, r }, key) => {
            const { value, note } = this.rowFacts(r.sub);
            const age = this.ageOf(s, r, ages);
            const label = this.rowLabel(s, r);
            return { key, values: { document: label, age }, cells: {
              document: UI.recordButton(label, r.id && label !== r.id ? r.id : ""),
              status: (stageChip(this.stageOf(s), "waiting") || UI.statusChip(s.title, "waiting")) + (note ? UI.tableText(note, "cell-muted") : ""),
              amount: UI.tableText(value || "—", "num"), age: age == null ? "—" : UI.tableText(this.waitingText(age)),
              actions: rowAction(s, r),
            } };
          }),
        });
        const figures = open.slice(0, 4).map((s) => ({ label: s.title, value: s.count, href: this.href(s.link) }));
        container.innerHTML = `${figures.length ? UI.kpiStrip(figures) : ""}${UI.card({
          title: "Needs you now", sub: this.esc(plural(total, "item")), cls: "u-mt-3",
          actions: decisions && Number(decisions.total) > 0 ? '<a class="btn btn-sm" href="#/decisions">All decisions</a>' : "",
          body: `<div data-workspace-table>${table}</div>`,
        })}${strip}${plan}${notices}`;
        UI.bindTable(container.querySelector("[data-workspace-table]"), { onOpen: (key, opener) => {
          const { s, r } = rows[Number(key)];
          const { value, note } = this.rowFacts(r.sub);
          UI.openPreview(container, { id: "workspaceRecord", title: this.rowLabel(s, r), number: r.id,
            status: UI.statusChip(s.title, "waiting"), href: this.href(r.link),
            facets: [["Value", this.esc(value)], ["Next step", this.esc(verbFor(s))]],
            body: note ? UI.whyDrawer(this.esc(note)) : "",
          }, { opener });
        } });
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
        UI.toast(`${no} is sent for approval.`, "success");
        await this.mount(container, { heading, dashboard });
      }));
    } catch (error) {
      if (document.body.contains(container)) container.innerHTML = `${heading ? `<h2 class="section-title">My Work</h2>` : ""}${error && error.status === 403 ? UI.noAccess({ what: "your work", error }) : UI.errorState({ title: "Your work could not load", text: "Reload the page; if it still fails, tell your administrator." })}`;
    }
  },
};

/** The home page: the person's own work (the dashboard's figures are at #/dashboard). */
const WorkspacePage = {
  render(container, { dashboard = false } = {}) {
    const me = (typeof Auth !== "undefined" && Auth.me) || {};
    const roles = typeof Nav !== "undefined" ? Nav.roles() : me.role ? [me.role] : [];
    container.innerHTML = `
      <div class="page-header">
        <h1>${dashboard ? "Dashboard" : "My Work"}</h1>
      </div>
      <div id="myWorkPane"></div>`;
    return WorkspaceView.mount(document.getElementById("myWorkPane"), { heading: false, dashboard });
  },
};

