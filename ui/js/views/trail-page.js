// The agent trail: what the assistant and agents did, oldest first, with the evidence behind each step.
// A person sees their own assistant session. An administrator, who already holds audit.view, sees every run in the
// company. Without that permission the Runs and Recommendations tabs stay on screen with one line saying who sees
// them; nothing is shown from another person's session.
const TrailPageView = {
  esc(value) {
    return escapeHtml(value);
  },

  words(value) {
    return String(value ?? "").trim().replace(/[._]+/g, " ")
      .replace(/\b(?:rfq|po|pr|mrp|gst|msme|hsn|tds|grn|sku|sap|erp|uom)\b/gi, (word) => word.toUpperCase());
  },

  agentName(value) {
    return this.labelKey(value) || "Assistant";
  },

  skillLabel(value) {
    const text = String(value ?? "").trim();
    const repeated = /^(\S+) \(\1\)$/.exec(text);
    const key = repeated ? repeated[1] : text;
    return key === "demand.need_check" ? "Check demand coverage" : this.labelKey(key) || "Step";
  },

  labelKey(value) {
    const key = String(value ?? "").trim();
    const labels = {
      rfq: "RFQ", request: "Requisition", qty: "Quantity", uom: "Unit",
      passes: "Eligibility check", passed: "Check result", checks: "Checks",
      invoice_ap: "Accounts payable automation", supplier_code: "Supplier reference",
      item_code: "Item reference", location_code: "Location reference", min_quotes: "Minimum quotes",
      left_out: "Excluded suppliers", invitees: "Invited suppliers", need_by: "Needed by",
    };
    if (Object.hasOwn(labels, key)) return labels[key];
    return this.words(key).replace(/^./, (letter) => letter.toUpperCase());
  },

  recKind(value) {
    const known = {
      rfq_draft: "RFQ draft",
      ranking: "Supplier ranking",
      order_explanation: "Order explanation",
      award: "Award",
      consolidation: "Consolidation",
      negotiation_brief: "Negotiation brief",
    };
    const key = String(value || "").trim();
    return known[key] || (key ? this.skillLabel(key) : "Recommendation");
  },

  when(iso) {
    return iso ? UI.dateTime(iso).replace(/\bSept\b/g, "Sep") : "";
  },

  plain(value) {
    if (value == null || typeof value === "object") return "";
    if (typeof value === "boolean") return value ? "Yes" : "No";
    return String(value).replace(/\s+/g, " ").trim()
      .replace(/\b\d{4}-\d{2}-\d{2}(?![\w-])/g, (date) => UI.filterDateText(date))
      .replace(/\bSept\b/g, "Sep")
      .replace(/(?:\bRs\.?\s*|₹\s*)(\d+(?:,\d+)*(?:\.\d{1,2})?)/gi, (_, amount) =>
        UI.money(amount.replaceAll(",", ""), true));
  },

  /** A link to the record an agent worked on, when the evidence names one and the screen exists. */
  /** An email's Message-ID is no name for a person: the subject (and who it went to) stands for it, the id is the hover. */
  isMessageId(value) {
    return /^<[^<>\s]+@[^<>\s]+>$/.test(String(value || "").trim());
  },

  documentCell(row) {
    if (!this.isMessageId(row.entity_id)) return UI.documentNumber(row.entity_id || "—", { stacked: true });
    const to = [].concat(row.after?.to || []).join(", ");
    return `<span title="${this.esc(row.entity_id)}">${this.esc(row.after?.subject || "Email message")}</span>` +
      (to ? `<div class="cell-muted">To ${this.esc(to)}</div>` : "");
  },

  recordLink(value) {
    const key = String(value || "").trim();
    if (key.startsWith("JOB-")) return "";
    const found = [
      [/^(?:REQ-[A-Z0-9-]+|PR-[A-Z0-9]+-\d{4}-\d+)$/i, "requisitions", ["request.view", "request.create", "request.view_own", "audit.view"]],
      [/^RFQ-[A-Z0-9-]+$/i, "rfqs", ["rfq.create", "rfq.send", "po.approve", "contract.manage", "contract.activate", "audit.view"]],
      [/^PO-[A-Z0-9-]+$/i, "purchase-orders", ["po.create", "po.approve", "po.send", "grn.create", "invoice.view"]],
      [/^(?:INV|PI|CN|DN)-[A-Z0-9-]+$/i, "invoices", ["invoice.view", "invoice.book", "invoice.match", "invoice.approve", "audit.view"]],
      [/^GRN-[A-Z0-9-]+$/i, "receiving", ["grn.create", "grn.inspect", "po.create", "audit.view"]],
      [/^MR-[A-Z0-9-]+$/i, "material-requests", ["material.manage"]],
      [/^SUP-[A-Z0-9-]+$/i, "vendors", ["supplier.view", "supplier.propose", "supplier.verify_bank", "supplier.activate", "supplier.documents", "audit.view"]],
      [/^(?:PR-\d{4}|PYR|PAYRUN)-[A-Z0-9-]+$/i, "payments", ["payment.view", "payment.approve"]],
    ].find(([pattern]) => pattern.test(key));
    if (found && Auth.can(...found[2])) return `#/${found[1]}/${encodeURIComponent(key)}`;
    return UI.documentInfo(key) && Auth.can("track.view") ? TrackView.href(key, true) : "";
  },

  /** The proposal behind a recommendation is decided in Decisions; there is no per-proposal page. */
  proposalLink(obj) {
    if (!obj || typeof obj !== "object") return "";
    const id = obj.proposal_id ?? obj[".proposal_id"];
    if (!id) return "";
    return `<a href="#/decisions">Open the proposal in Decisions</a>`;
  },

  /** A short sentence about a step, from the fields the server sent. */
  summary(row) {
    const result = row.result && typeof row.result === "object" ? row.result : null;
    if (result) {
      const preferred = ["error", "message", "summary", "detail", "status", "found", "count", "rows", "document"];
      const key = preferred.find((k) => result[k] !== undefined && result[k] !== null && result[k] !== "");
      if (key) {
        const text = this.plain(result[key]);
        if (text) return `${key === "error" ? "Refused" : this.labelKey(key)}: ${text}`;
      }
      const first = Object.entries(result).find(([, v]) => this.plain(v));
      if (first) return `${this.labelKey(first[0])}: ${this.plain(first[1])}`;
    }
    const args = row.args && typeof row.args === "object" ? row.args : null;
    if (args) {
      const first = Object.entries(args).find(([, v]) => this.plain(v));
      if (first) return `${this.labelKey(first[0])}: ${this.plain(first[1])}`;
    }
    return "";
  },

  /** The evidence behind one step: what it used and what came back, in labelled lines. */
  evidence(row) {
    const blocks = [];
    if (row.args && typeof row.args === "object" && Object.keys(row.args).length) {
      blocks.push(`<div><div class="cell-muted u-strong">What it used</div>${this.evidenceList(row.args)}</div>`);
    }
    if (row.result !== undefined && row.result !== null && row.result !== "") {
      blocks.push(`<div><div class="cell-muted u-strong">What came back</div>${this.evidenceList(row.result)}</div>`);
    }
    return blocks.length ? blocks.join("") : `<div class="cell-muted">No further detail was recorded.</div>`;
  },

  evidenceValue(key, value) {
    if (value === null || value === undefined || value === "") return "—";
    if (Array.isArray(value)) {
      return value.length ? `<ol class="u-plain-list u-stack-sm">${value.map((entry) =>
        `<li>${this.evidenceValue(key, entry)}</li>`).join("")}</ol>` : "None";
    }
    if (typeof value === "object") return this.evidenceList(value);
    const href = this.recordLink(value);
    if (href || UI.documentInfo(value)) return UI.documentNumber(value, { href });
    if (/^(?:passes|passed|ok|eligible|checks_passed|within_limit)$/.test(key) && /^(?:true|false)$/.test(String(value))) {
      const passed = String(value) === "true";
      return UI.statusChip(passed ? "Pass" : "Fail", passed ? "done" : "blocked");
    }
    if (key === "status" && /^(?:pass|fail)$/.test(value)) {
      return UI.statusChip(value === "pass" ? "Pass" : "Fail", value === "pass" ? "done" : "blocked");
    }
    if (/^(?:qty|quantity|unit_price|estimate|amount|limit|total|net|taxable|gross|price)$/.test(key)
        && /^[+-]?\d+(?:\.\d+)?$/.test(String(value))) {
      return /^(?:qty|quantity)$/.test(key) ? this.esc(formatQty(value)) : UI.money(value, true);
    }
    if (key === "uom") return this.esc(String(value).toUpperCase());
    if (/^(?:status|mode|outcome)$/.test(key)) return this.esc(this.labelKey(value));
    if (/^\d{4}-\d{2}-\d{2}T/.test(String(value))) return this.esc(this.when(value));
    return this.esc(this.plain(value));
  },

  evidenceList(obj) {
    if (!obj || typeof obj !== "object" || Array.isArray(obj)) return this.evidenceValue("", obj);
    const name = obj.item_name || obj.supplier_name || obj.location_name || obj.name || obj.description;
    const code = obj.item || obj.item_code || obj.supplier_code || obj.location_code || obj.code || obj.location;
    const quantity = obj.qty ?? obj.quantity;
    const hidden = new Set(["item_name", "supplier_name", "location_name", "name", "description"]);
    if (name && code) {
      for (const key of ["item", "item_code", "supplier_code", "location_code", "code", "location"]) {
        if (obj[key] === code) hidden.add(key);
      }
    }
    if (quantity != null) ["qty", "quantity", "uom"].forEach((key) => hidden.add(key));
    const rows = Object.entries(obj).filter(([key]) => !hidden.has(key)).map(([key, value]) =>
      `<div><dt>${this.esc(this.labelKey(key))}</dt><dd>${this.evidenceValue(key, value)}</dd></div>`);
    if (quantity != null) rows.unshift(`<div><dt>Quantity</dt><dd>${this.evidenceValue("qty", quantity)}${obj.uom ? " " + this.evidenceValue("uom", obj.uom) : ""}</dd></div>`);
    const head = name ? `<div class="u-strong">${this.evidenceValue("name", name)}${code ? ` <span class="doc-no cell-muted">${this.evidenceValue("code", code)}</span>` : ""}</div>` : "";
    return head + (rows.length ? `<dl class="facts facts-stack">${rows.join("")}</dl>` : head ? "" : "No details");
  },

  async audit(container, { document: entity = "", event = "", since = "", actor = "", action = "", autopilot = "" } = {}) {
    if (!Auth.can("audit.view")) {
      container.innerHTML = UI.noAccess({ what: "audit" });
      return;
    }
    container.innerHTML = ConfigUI.header("Audit log", '<button class="btn" type="button" data-audit-export disabled>Export</button>', "Audit & jobs") + `
      <form class="suite-filters suite-filter-fields u-mb-3" data-audit-filters>
        ${FinanceDisplay.dateField({ label: "From", name: "since", optional: true, value: since })}
        ${UI.filterSelect({ label: "Who", name: "actor", options: [["", "Anyone"]], value: "" })}
        ${UI.filterSelect({ label: "Action", name: "action", options: action ? [["", "Any action"], [action, this.auditAction(action)]] : [["", "Any action"]], value: action })}
        <label>Document number<input type="search" name="document" value="${this.esc(entity)}" autocomplete="off"></label>
        <label class="u-row"><input type="checkbox" name="autopilot" value="true"${autopilot === "true" ? " checked" : ""}> Autopilot only</label>
      </form><div data-audit-period class="u-mb-3"></div><div data-audit-results>${UI.loadingState(4)}</div>`;
    const form = container.querySelector("[data-audit-filters]");
    const host = container.querySelector("[data-audit-results]");
    const download = container.querySelector("[data-audit-export]");
    if (event) form.insertAdjacentHTML("beforebegin", '<div class="u-mb-3"><a class="btn btn-sm" href="#/audit-jobs/audit">Show all audit events</a></div>');
    const period = container.querySelector("[data-audit-period]");
    const dates = [["", "Any time"], [businessToday(), "Today"], [businessDate(-6), "7 days"], [businessDate(-29), "30 days"]];
    const paintPeriod = (selected) => {
      period.innerHTML = UI.filterChips({ label: "Period", items: dates.map(([key, label]) => ({ key, label, active: key === selected })) });
    };
    let request;
    let limit = event ? 500 : 100;
    const load = async ({ since, actor, action, document, autopilot }, isCurrent = () => true) => {
      const turn = request = {};
      download.disabled = true;
      const current = () => host.isConnected && isCurrent() && turn === request;
      const query = new URLSearchParams({ limit });
      if (since) query.set("since", `${since}T00:00:00+05:30`);
      if (actor) query.set("actor_id", actor);
      if (action) query.set("action", action);
      if (document.trim()) query.set("entity_id", document.trim());
      try {
        const entries = await API.getJSON(`/api/admin/audit${query.size ? "?" + query : ""}`);
        if (!current()) return;
        for (const row of entries.filter((entry) => entry.actor_id != null)) {
          const select = form.elements.actor;
          if ([...select.options].some((option) => option.value === String(row.actor_id))) continue;
          const label = this.auditActor(row);
          select.add(new Option(label, row.actor_id));
        }
        if (actor && ![...form.elements.actor.options].some((option) => option.value === actor)) {
          form.elements.actor.add(new Option("Selected person", actor));
        }
        form.elements.actor.value = actor;
        const actions = form.elements.action;
        for (const code of new Set(entries.map((entry) => entry.action).filter(Boolean))) {
          if (![...actions.options].some((option) => option.value === code)) actions.add(new Option(this.auditAction(code), code));
        }
        const rows = entries.filter((entry) => (!event || String(entry.id) === event) &&
          (autopilot !== "true" || this.isAutopilot(entry)));
        const details = (row) => this.auditChanges(row.before, row.after);
        download.disabled = !rows.length;
        download.onclick = () => ConfigUI.exportRows("audit-log",
          ["Time", "Who", "What", "Document", "Before", "After", "Rule version", "Reason"],
          rows.map((row) => [row.at, this.auditActor(row), this.auditAction(row.action), row.entity_id,
            row.before == null ? "" : JSON.stringify(row.before), row.after == null ? "" : JSON.stringify(row.after),
            row.rule_version, row.reason]));
        if (event && rows.length) {
          const [row] = rows;
          host.innerHTML = UI.card({ title: this.auditAction(row.action), body: UI.facts([
            ["Time", UI.dateTime(row.at)], ["Person", this.esc(this.auditActor(row))],
            ["Record", this.isMessageId(row.entity_id) ? this.documentCell(row) : UI.documentNumber(row.entity_id, { href: this.recordLink(row.entity_id) })],
            ["Reason", this.esc(row.reason || "")], ["Rule version", this.esc(UI.ruleWords(row.rule_version))],
          ]) + (details(row) || UI.recordEmpty("No values recorded.")) });
          return;
        }
        host.innerHTML = UI.card({ cls: "control-wrap-table", body: UI.dataTable({
          label: "Audit events", minWidth: 560, open: true, empty: "No audit events match",
          columns: [{ key: "date", label: "Time" }, { key: "actor", label: "Who" },
            { key: "action", label: "What" }, { key: "document", label: "Document" }],
          rows: rows.map((row) => ({
            key: row.id, values: { date: row.at },
            cells: {
              date: UI.dateTime(row.at), actor: this.isAutopilot(row) ? UI.pill("Autopilot", "info") : UI.tableText(this.auditActor(row)),
              action: UI.recordButton(this.auditAction(row.action)) + (details(row) ? `<details style="max-width:32rem">
                <summary>Before and after</summary>${details(row)}
                ${row.rule_version ? UI.facts([["Rule version", this.esc(UI.ruleWords(row.rule_version))]]) : ""}</details>` : ""),
              document: this.documentCell(row),
            },
          })),
        }), foot: `<div class="page-header-row"><span class="cell-muted">${plural(rows.length, "event")}</span>
          ${!event && entries.length === limit && limit < 500 ? '<button type="button" class="btn" data-audit-more>Show more</button>' : ""}</div>` });
        host.querySelector("[data-audit-more]")?.addEventListener("click", async (click) => {
          const button = click.currentTarget;
          button.disabled = true;
          limit = Math.min(limit + 100, 500);
          await load({ since, actor, action, document, autopilot });
        });
        UI.bindTable(host, { onOpen: (key, opener) => {
          const row = rows.find((entry) => String(entry.id) === key);
          if (!row) return;
          const doc = this.recordLink(row.entity_id);
          const auditQuery = new URLSearchParams({ event: row.id, since, actor, action, document, autopilot: autopilot || "" });
          UI.openPreview(host, {
            id: "audit-preview", title: this.auditAction(row.action), number: this.isMessageId(row.entity_id) ? "" : row.entity_id || "",
            href: doc || (!event ? "#/audit-jobs/audit?" + auditQuery : ""),
            openLabel: doc ? "Open document" : "Open full page",
            status: UI.pill("Recorded", "done"), owner: this.auditActor(row),
            facets: [["Time", UI.dateTime(row.at)], ["Record type", this.esc(this.auditAction(row.entity))]],
            items: details(row),
            body: UI.facts([["Reason", this.esc(row.reason || "—")],
              ["Rule version", this.esc(UI.ruleWords(row.rule_version))]]),
            activity: [{ title: this.auditAction(row.action), date: row.at, detail: this.auditActor(row) }],
          }, { opener });
        } });
      } catch (error) {
        if (!current()) return;
        host.innerHTML = error.status === 403 ? UI.noAccess({ what: "audit" }) : UI.errorState({ title: "Audit could not load" });
      }
    };
    const read = () => {
      const since = FinanceDisplay.readDate(form.elements.since);
      return since !== null && form.checkValidity()
        ? { ...Object.fromEntries(new FormData(form)), since, autopilot: form.elements.autopilot.checked ? "true" : "" } : null;
    };
    paintPeriod(since);
    UI.bindFilterChips(period, (key) => {
      form.elements.since.value = key ? UI.filterDateText(key) : "";
      form.elements.since.dispatchEvent(new Event("change", { bubbles: true }));
    });
    UI.bindFilters(form, { panel: host, read, onChange: (values, { isCurrent }) => {
      limit = event ? 500 : 100;
      paintPeriod(values.since);
      Router.rememberFilters(AuditList.params(values));
      return load(values, isCurrent);
    } });
    await load({ ...read(), actor });
  },

  auditChanges(before, after) {
    const record = (value) => value && typeof value === "object" && !Array.isArray(value);
    if ((before != null && !record(before)) || (after != null && !record(after))) {
      return UI.facts([["Before", this.evidenceList(before)], ["After", this.evidenceList(after)]]);
    }
    const fields = [...new Set([...Object.keys(before || {}), ...Object.keys(after || {})])];
    if (!fields.length) return "";
    return `<div class="suite-table-scroll"><table class="data-table control-diff">
      <thead><tr><th scope="col">Field</th><th scope="col">Before</th><th scope="col">After</th></tr></thead>
      <tbody>${fields.map((key) => `<tr><th scope="row">${this.esc(this.labelKey(key))}</th>
        <td>${this.evidenceValue(key, before?.[key])}</td><td>${this.evidenceValue(key, after?.[key])}</td></tr>`).join("")}</tbody>
    </table></div>`;
  },

  isAutopilot(row) {
    return ["service", "rule"].includes(row.actor_type) && /^autopilot(?:\.|$)/.test(row.actor_id || "");
  },

  auditActor(row) {
    return this.isAutopilot(row) ? "Autopilot" : row.actor_name || UI.actor(row);
  },

  auditAction(code) {
    const labels = {
      "otp.use": "Used a one-time code", "otp.issue": "Issued a one-time code", "email.send": "Sent an email",
      "rfq.view": "Viewed quotation request", "rfq.send": "Sent quotation request", "request.approve": "Approved request",
      "po.send": "Sent purchase order", "po.issue": "Issued purchase order", "po.acknowledge": "Supplier answered order",
      "grn.post": "Posted goods receipt", "supplier_portal.rate_hit": "Supplier portal limit reached",
      "tds.propose": "Proposed tax deduction at source", "ai.feed.publish": "Published AI activity", "job.requeue": "Queued job for retry",
    };
    if (Object.hasOwn(labels, code)) return labels[code];
    return String(code || "").split(".").map((part) =>
      part.replace(/_/g, " ").replace(/^./, (initial) => initial.toUpperCase())).join(" · ") || "—";
  },

  activityStatus(value) {
    const tone = ({ failed: "blocked", rejected: "blocked", waiting: "waiting", proposed: "waiting",
      accepted: "done", finished: "done", done: "done" })[value] || "draft";
    return UI.statusChip(this.agentName(value || "Unknown"), tone);
  },

  activityList(label, rows) {
    const columns = [
      { key: "title", label: "Activity" }, { key: "ref", label: "Reference" },
      { key: "date", label: "Time" }, { key: "status", label: "Status" },
    ];
    return UI.dataTable({ label, columns, open: true, minWidth: 525, empty: `No ${label.toLowerCase()} yet`,
      rows: rows.map((row) => ({
        key: row.id, values: { date: row.at },
        cells: { title: UI.recordButton(row.title), date: this.when(row.at) || "—",
          ref: UI.tableText(row.ref || "—", "doc-no"), status: row.status ? this.activityStatus(row.status) : "—" },
      })),
    });
  },

  async render(container) {
    const canSeeAll = Auth.can("audit.view");
    container.innerHTML = `
      <div class="page-header page-header-row">
        <div>
          <h1>AI activity</h1>
        </div>
        ${UI.pageActions('<a class="btn btn-primary btn-sm" id="openAssistantBtn" href="#/assistant"><i class="ti ti-sparkles" aria-hidden="true"></i>Ask Assistant</a>',
          canSeeAll ? ['<a class="btn btn-sm" href="#/audit-jobs/model-calls">Model calls</a>',
            '<a class="btn btn-sm" href="#/audit-jobs/rule-decisions">Rule decisions</a>'] : [])}
      </div>
      <div id="trailBody">${UI.loadingState(4, "Loading the trail…")}</div>`;
    // The tabs stay for everyone; only what is inside them is withheld.
    const withheld = `<p class="cell-muted u-text-sm">Only an auditor sees every agent run.</p>`;
    const [steps, runs, recs] = await Promise.all([
      this.stepsHtml(canSeeAll),
      canSeeAll ? this.runsHtml() : { html: `<div id="fullTrailRuns">${withheld}</div>` },
      canSeeAll ? this.recommendationsHtml() : { html: `<div id="fullTrailRecommendations">${withheld}</div>` },
    ]);
    const body = document.getElementById("trailBody");
    if (!body) return; // the person has gone to another page
    // every tab is drawn; without audit.view the last two hold a quiet line instead of the records
    body.innerHTML = UI.tabs("trailTabs", [
      ...(canSeeAll ? [{ key: "calls", label: "Model calls", html: "<div data-activity-model-calls></div>" }] : []),
      { key: "steps", label: "Steps", count: steps.count, html: steps.html },
      { key: "runs", label: "Runs", count: runs.count, html: runs.html },
      { key: "recommendations", label: "Recommendations", count: recs.count, html: recs.html },
    ], canSeeAll ? "calls" : "steps");
    const calls = body.querySelector("[data-activity-model-calls]");
    if (calls) void this.modelActivity(calls, runs.rows?.at(-1));
    [steps, runs, recs].forEach(({ id, rows, preview }) => {
      if (!rows) return;
      const list = body.querySelector(`#${id}`);
      const table = list?.querySelector(".suite-table-scroll");
      if (!table) return;
      UI.bindTable(table, { onOpen: (key, opener) => {
        const row = rows.find((entry) => String(entry.id) === key);
        const options = preview(row);
        const panel = UI.openPreview(body, {
          id: "activity-preview", title: row.title, number: row.ref || "",
          status: row.status ? this.activityStatus(row.status) : "",
          facets: [["Time", this.when(row.at)]], ...options,
        }, { opener });
        options.load?.(panel.querySelector("[data-activity-detail]"));
      } });
    });
  },

  async modelActivity(host, latestRun) {
    const [, latest] = await Promise.all([
      ModelCallsView.render(host, { embedded: true }),
      API.getJSON("/api/admin/rule-evaluations?limit=1").catch(() => []),
    ]);
    if (!host.isConnected) return;
    host.insertAdjacentHTML("afterend", `<div class="form-grid u-mt-3">
      ${UI.card({ title: "Latest rule decision", body: latest.length ? `<a href="#/audit-jobs/rule-decisions">${this.esc(this.auditAction(latest[0].key))}</a>
        <p class="cell-muted">${UI.dateTime(latest[0].at)} · ${this.esc(UI.ruleWords(latest[0].version))}</p>` : UI.recordEmpty("No rule has decided anything yet") })}
      ${UI.card({ title: "Latest agent run", body: latestRun ? `<a href="#/audit-jobs/agent-runs/${encodeURIComponent(latestRun.id)}">${this.esc(latestRun.title)}</a>
        <p class="cell-muted">${UI.dateTime(latestRun.at)}</p>` : UI.recordEmpty("No agent has run yet") })}
    </div>`);
  },

  async stepsHtml(canSeeAll) {
    let rows;
    try {
      rows = await API.getTrail(canSeeAll ? { limit: 200 } : { session_id: Conversation.sessionId, limit: 200 });
    } catch (error) {
      return { html: `<div id="fullTrailList">${error && error.status === 403 ? UI.noAccess({ what: "AI activity" }) : UI.errorState({ title: "The trail could not load", text: "Reload this page; if it still fails, tell your administrator." })}</div>` };
    }
    const shown = (Array.isArray(rows) ? rows : [])
      .filter((row) => canSeeAll || String(row.session_id || "") === String(Conversation.sessionId || ""))
      .map((row) => ({ ...row, _at: Date.parse(row.created_at) || 0 }))
      .sort((a, b) => (a._at - b._at) || (Number(a.id) - Number(b.id))); // oldest first
    const id = "fullTrailList";
    const items = shown.map((row) => ({
      ...row, title: this.skillLabel(row.skill || row.name), ref: this.agentName(row.agent),
      at: row.created_at, status: row.status,
    }));
    return { id, rows: items, count: items.length, html: `<div id="${id}">${this.activityList("Agent steps", items)}</div>`,
      preview: (row) => ({ body: UI.facts([["Summary", this.esc(this.summary(row))]]) +
        this.evidence(row) + (this.proposalLink(row.result) || this.proposalLink(row.args)) }) };
  },

  async runsHtml() {
    let runs;
    try {
      runs = await API.getJSON("/api/admin/agent-runs?limit=25");
    } catch {
      return { html: `<div id="fullTrailRuns">${UI.errorState({ title: "Runs could not be loaded", text: "Reload the trail; if it still fails, tell your administrator." })}</div>` };
    }
    const id = "fullTrailRuns";
    const rows = (Array.isArray(runs) ? runs : []).slice().sort((a, b) => Number(a.id) - Number(b.id))
      .map((run) => ({ ...run, title: this.agentName(run.agent), ref: `Run ${run.id}`, at: run.started_at }));
    return { id, rows, count: rows.length, html: `<div id="${id}">${this.activityList("Runs", rows)}</div>`,
      preview: (run) => ({ href: "#/audit-jobs/agent-runs", body: '<div data-activity-detail></div>',
        load: (detail) => this.loadRun(run.id, detail) }) };
  },

  async loadRun(id, body) {
    body.innerHTML = UI.loadingState(3);
    let d;
    try {
      d = await API.getJSON(`/api/admin/agent-runs/${encodeURIComponent(id)}`);
    } catch {
      body.innerHTML = UI.errorState({ title: "This run could not load", text: "Reload the trail; if it still fails, tell your administrator." });
      return;
    }
    const steps = Array.isArray(d.steps) ? d.steps : [];
    const calls = Array.isArray(d.tool_audit) ? d.tool_audit : [];
    const recs = Array.isArray(d.recommendations) ? d.recommendations : [];
    const stepRows = steps.map((s) => `<article class="trail-entry u-mt-3">
      <div class="trail-entry-top"><span class="trail-agent">${this.esc(this.agentName(s.kind))}</span><span class="trail-time">${this.esc(this.when(s.at))}</span></div>
      <div class="trail-skill">${this.esc(this.skillLabel(s.name))}</div>
      <details class="more u-mt-2"><summary class="u-text-sm">Show the evidence</summary>
        <div class="u-mt-2">${this.evidence({ args: s.detail && s.detail.args, result: s.detail && (s.detail.result || s.detail) })}</div>
      </details>
    </article>`).join("");
    const callRows = calls.map((c) => `<li class="u-text-sm">${this.esc(this.skillLabel(c.action || "tool call"))}${c.after ? this.evidenceList(c.after) : ""}${c.at ? ` · ${this.esc(this.when(c.at))}` : ""}</li>`).join("");
    const recRows = recs.map((r) => `<article class="u-mt-3">
      <div class="u-strong u-text-sm">${this.esc(this.recKind(r.kind))} · ${this.esc(this.words(r.status))}</div>
      <p class="u-text-sm u-mt-2">${this.esc(this.plain(r.summary))}</p>
      <p class="u-m-0 u-text-sm">${r.business_key ? `${this.recordLink(r.business_key) ? `<a href="${this.esc(this.recordLink(r.business_key))}">Open ${this.esc(r.business_key)}</a>` : this.esc(r.business_key)} ` : ""}${this.proposalLink(r)}</p>
    </article>`).join("");
    body.innerHTML = `
      <dl class="facts facts-stack">
        <div><dt>Status</dt><dd>${this.esc(this.words(d.run.status) || "unknown")}</dd></div>
        <div><dt>Started</dt><dd>${this.esc(this.when(d.run.started_at) || "—")}</dd></div>
        <div><dt>Finished</dt><dd>${this.esc(this.when(d.run.finished_at) || "—")}</dd></div>
        <div><dt>Input</dt><dd>${this.evidenceList(d.run.input)}</dd></div>
      </dl>
      ${stepRows || `<p class="cell-muted u-text-sm">No steps were recorded.</p>`}
      ${callRows ? `<div class="u-mt-3"><div class="cell-muted u-strong">Tool calls</div><ul class="u-list u-mt-2">${callRows}</ul></div>` : ""}
      ${recRows ? `<div class="u-mt-3"><div class="cell-muted u-strong">Recommendations</div>${recRows}</div>` : ""}`;
  },

  async recommendationsHtml() {
    let rows;
    try {
      rows = await API.getJSON("/api/admin/recommendations?limit=100");
    } catch {
      return { html: `<div id="fullTrailRecommendations">${UI.errorState({ title: "Recommendations could not be loaded", text: "Reload the trail; if it still fails, tell your administrator." })}</div>` };
    }
    const id = "fullTrailRecommendations";
    const items = (Array.isArray(rows) ? rows : []).slice().sort((a, b) => Number(a.id) - Number(b.id))
      .map((row) => ({ ...row, title: this.recKind(row.kind), ref: row.business_key, at: row.created_at }));
    return { id, rows: items, count: items.length, html: `<div id="${id}">${this.activityList("Recommendations", items)}</div>`,
      preview: (row) => ({
        href: this.recordLink(row.business_key), body: UI.facts([["Summary", this.esc(this.plain(row.summary))]]) +
          this.proposalLink(row) + '<div data-activity-detail></div>',
        load: (detail) => this.loadRecommendation(row.id, detail),
      }) };
  },

  async loadRecommendation(id, body) {
    body.innerHTML = UI.loadingState(2);
    let d;
    try {
      d = await API.getJSON(`/api/admin/recommendations/${encodeURIComponent(id)}`);
    } catch {
      body.innerHTML = UI.errorState({ title: "This recommendation could not load", text: "Reload the trail; if it still fails, tell your administrator." });
      return;
    }
    const figures = d.engine_figures && typeof d.engine_figures === "object" ? d.engine_figures : null;
    const evidence = d.evidence && typeof d.evidence === "object" ? d.evidence : null;
    const rules = d.rule_versions && typeof d.rule_versions === "object" ? d.rule_versions : null;
    body.innerHTML = `
      <div class="u-stack-sm">
        <div><div class="cell-muted u-strong">The figures it used</div>
          ${figures ? this.evidenceList(figures) : `<div class="cell-muted u-text-sm">No figures were recorded.</div>`}</div>
        ${evidence ? `<div><div class="cell-muted u-strong">Its evidence</div>${this.evidenceList(evidence)}</div>` : ""}
        ${rules ? `<div><div class="cell-muted u-strong">Rules and versions</div>${this.evidenceList(rules)}</div>` : ""}
        <div class="u-text-sm">${this.proposalLink(d)}${d.run ? `${d.proposal_id ? " · " : ""}Run ${this.esc(d.run.id)}${d.run.started_by ? `, ${this.esc(this.words(d.run.started_by))}` : ""}` : ""}</div>
      </div>`;
  },
};
