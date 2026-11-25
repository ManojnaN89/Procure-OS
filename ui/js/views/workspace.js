const WorkspaceView = {
  esc(value) {
    return String(value ?? "").replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;").replace(/"/g, "&quot;");
  },

  SEVERITY: { high: "badge-rejected", medium: "badge-pending", low: "badge-approved" },

  // What the person does with each kind of item: one plain verb per row.
  VERBS: {
    drafts: "Submit", returned: "Change", requests: "Review", orders: "Review", payment_runs: "Approve", releases: "Review",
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

  // an amount sent as plain digits ("1,16,000.00" or "116,000.00") is shown the Indian way, with the rupee sign
  money(sub) {
    return /^\d[\d,]*\.\d{2}$/.test(sub) ? formatCurrency(Number(sub.replace(/,/g, ""))) : sub;
  },

  // an amount the server already wrote ("₹ 3,800.00") reads the same way as the rest of the screen
  amount(text) {
    const digits = String(text || "").replace(/[^\d.]/g, "");
    return digits && Number.isFinite(Number(digits)) ? formatCurrency(Number(digits)) : text;
  },

  // The first thing to do: how much is waiting, and one button for the item at the top of the first list.
  startHere(w) {
    const open = (w.sections || []).filter((s) => s.count > 0 && s.rows.length);
    if (!open.length) return "";
    const total = open.reduce((n, s) => n + s.count, 0);
    const first = open[0];
    return `
      <div class="start-here">
        <div class="start-here-text">
          <div class="start-here-count">${this.esc(total)} thing${total === 1 ? "" : "s"} need${total === 1 ? "s" : ""} you</div>
          <div>Start with the first of <strong>${this.esc(first.title.charAt(0).toLowerCase() + first.title.slice(1))}</strong>, or pick any item below.</div>
        </div>
        <a class="btn btn-primary btn-lg" href="${this.href(first.rows[0].link)}">${this.esc(this.VERBS[first.key] || "Open")}<i class="ti ti-arrow-right" aria-hidden="true"></i></a>
      </div>`;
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
          <span class="sub"> · ${this.esc(line.qty)} ${this.esc(line.uom)}, due ${formatDate(line.need_by)} · ${this.esc(line.stage_name)}</span></span>
        <span class="go">Next ›</span></a>`;
    }).join("");
    return `
      <div class="todo-group">
        <div class="todo-head">
          <h2>Waiting for you on the plan <span class="todo-count">${waiting.length}</span></h2>
          <a class="btn btn-sm" href="#/plan-tracker">See all</a>
        </div>
        ${rows}
        ${waiting.length > 5 ? `<div class="todo-more">and ${waiting.length - 5} more</div>` : ""}
      </div>`;
  },

  async mount(container, { heading = true } = {}) {
    if (!container) return;
    container.innerHTML = `${heading ? `<h2 class="section-title">My work</h2>` : ""}${UI.loadingState(4, "Loading what waits on you…")}`;
    try {
      const w = await API.getJSON("/api/workspace");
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
        const seen = new Set(sections.flatMap((s) => s.rows.map((r) => r.label)));
        const extra = (mine || []).filter((r) => r.status === "draft" && r.mine && !seen.has(r.id));
        if (drafts || extra.length) {
          const target = drafts || { key: "drafts", title: "Drafts to submit", link: "#/requisitions", count: 0, rows: [] };
          target.title = "Drafts to submit";
          target.count += extra.length;
          target.rows = target.rows.concat(extra.map((r) => ({ id: r.id, label: r.id, sub: r.amount, link: `#/requisitions/${r.id}`, submit: true })));
          if (!drafts) sections.unshift(target);
        }
        w.sections = sections;
      }
      const alerts = (w.alerts || []).map((a) => `
        <a class="todo-row" href="${this.href(a.link)}">
          <span><span class="badge ${this.SEVERITY[a.severity] || ""}">${this.esc(a.severity)}</span>
            <span style="margin-left:8px;">${this.esc(a.title)}</span>
            <div class="sub">${this.esc(a.detail)}</div></span>
          <span class="go">Open ›</span>
        </a>`).join("");
      const viewing = (w.roles || []).join() === "Admin" && !!w.flow; // the administrator only watches
      const sections = (w.sections || []).filter((s) => s.count > 0).map((s) => {
        const verb = viewing ? "View" : "Next";
        // the stage this work belongs to, in the one vocabulary the tracker and the strips use
        const chip = stageChip(workStage(s.key), "waiting");
        return `
        <div class="todo-group">
          <div class="todo-head">
            <h2>${this.esc(s.title)} <span class="todo-count">${this.esc(s.count)}</span></h2>
            <a class="btn btn-sm" href="${this.href(s.link)}">See all</a>
          </div>
          ${s.rows.map((r) => {
            const canSubmit = r.submit || s.key === "drafts";
            const amount = s.key === "drafts" ? this.amount(r.sub) : this.money(r.sub);
            const body = `${chip ? `${chip} ` : ""}${this.esc(r.label)}${r.sub ? `<span class="sub"> · ${this.esc(amount)}</span>` : ""}`;
            // a draft gets the verb that changes it: Submit, here, not another page's button
            if (canSubmit && !viewing) {
              return `<div class="todo-row">
                <a href="${this.href(r.link)}" style="color:inherit;text-decoration:none;min-width:0;">${body}</a>
                <button type="button" class="btn btn-sm btn-primary draft-submit" data-no="${this.esc(r.id)}">Submit</button>
              </div>`;
            }
            return `<a class="todo-row" href="${this.href(r.link)}">
              <span>${body}</span>
              <span class="go">${this.esc(verb)} ›</span></a>`;
          }).join("")}
          ${s.count > s.rows.length ? `<div class="todo-more">and ${this.esc(s.count - s.rows.length)} more</div>` : ""}
        </div>`;
      }).join("");
      const role = (w.roles || [])[0];
      const next = this.NEXT[role];
      const start = viewing ? "" : this.startHere(w);
      const plan = this.planSection(planLines);
      const empty = !sections && !alerts && !plan
        ? `<div class="next-up"><strong>Nothing is waiting for you.</strong><br>${next ? `When you have a moment: ${this.esc(next.text)}.<br><a class="btn btn-primary" href="${this.href(next.link)}">${this.esc(next.label)}</a>` : "Everything in your area is up to date."}</div>`
        : "";
      const strip = w.flow
        ? `<div class="flow-steps">${w.flow.map((f, i) => `<a class="flow-step${f.count ? " has" : ""}" href="${this.href(f.link)}"><span class="n">${this.esc(f.count)}</span><span class="t">${i + 1}. ${this.esc(f.title)}</span></a>`).join("")}</div>`
        : "";
      const title = heading
        ? `<h2 class="section-title">${viewing ? "Everything in the flow" : "My work"}${(w.roles || []).length ? ` <span class="cell-muted" style="font-weight:400;">· ${this.esc(w.roles.join(", "))}</span>` : ""}</h2>`
        : "";
      container.innerHTML = `
        ${strip}
        ${title}
        ${start}
        ${plan}
        ${alerts ? `<div class="todo-group"><div class="todo-head"><h2>Alerts <span class="todo-count">${this.esc((w.alerts || []).length)}</span></h2></div>${alerts}</div>` : ""}
        ${sections}${empty}
        ${!viewing ? `<p class="cell-muted" style="margin-top:16px;">Everything waiting for a decision from you, one list: <a href="#/decisions">Decisions</a>.</p>` : ""}`;
      container.querySelectorAll(".draft-submit").forEach((btn) => btn.addEventListener("click", async () => {
        const no = btn.dataset.no;
        btn.disabled = true;
        const res = await API.postJSON(`/api/requisitions/${encodeURIComponent(no)}/submit`, {});
        if (!res.ok) {
          UI.toast(res.data.detail || "The request was not submitted.", "warning");
          btn.disabled = false;
          return;
        }
        UI.toast(`${no} is sent for approval.`, "success");
        await this.mount(container, { heading });
      }));
    } catch {
      if (document.body.contains(container)) container.innerHTML = `${heading ? `<h2 class="section-title">My work</h2>` : ""}${UI.errorState({ title: "Your work could not load", text: "Reload the page; if it still fails, tell your administrator." })}`;
    }
  },
};

/** The home page: the person's own work (the dashboard's figures are at #/dashboard). */
const WorkspacePage = {
  render(container) {
    const me = (typeof Auth !== "undefined" && Auth.me) || {};
    const roles = typeof Nav !== "undefined" ? Nav.roles() : me.role ? [me.role] : [];
    container.innerHTML = `
      <div class="page-header">
        <h1>My work</h1>
        <p>${roles.length ? `Everything waiting on you as ${escapeHtml(roles.join(", "))}. ` : ""}Each row says which step of the purchase it is at.</p>
      </div>
      <div id="myWorkPane"></div>`;
    return WorkspaceView.mount(document.getElementById("myWorkPane"), { heading: false });
  },
};

