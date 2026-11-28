/**
 * Plan to RFQ: every open plan line the ERP sent, through the seven stages — ERP sync, MRP run, store check,
 * shortages, purchase request, approval, RFQ. The Stitch layout's weekly matrix becomes one row per plan line (the
 * API gives no week number on a line, so none is invented); each stage cell shows its own state, record and person.
 *
 * A13a kit: .page-header/.page-actions, .kpi, .card, .filter-bar/.chip, .table-wrap > table.data-table, .pill,
 * .doc-no, .stage-strip, UI.kpi/UI.pill/UI.stageStrip/UI.card/UI.emptyState/UI.loadingState/UI.errorState.
 * Read only: everything comes from /api/trace/plan, /api/shortages and /api/rfqs (the tracker endpoint is
 * /api/trace/plan; there is no /api/plan-tracker route).
 */
const PlanTrackerView = {
  lines: [],
  shortages: 0,
  rfqs: [],
  asOf: "",
  filter: "all",

  esc(value) {
    return String(value ?? "").replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;").replace(/"/g, "&quot;");
  },

  can(permission) {
    return typeof Auth !== "undefined" && Auth.can(permission);
  },

  /** The doors to the ERP connection and MRP, only for people who may open them. */
  links(primary) {
    const erp = this.can("admin.erp")
      ? `<a class="btn btn-sm${primary ? " btn-primary" : ""}" href="#/erp"><i class="ti ti-plug-connected" aria-hidden="true"></i>${primary ? "Open the ERP connection" : "ERP connection"}</a>` : "";
    const mrp = this.can("mrp.run")
      ? `<a class="btn btn-sm" href="#/mrp"><i class="ti ti-sitemap" aria-hidden="true"></i>${primary ? "Open MRP" : "MRP"}</a>` : "";
    return erp + mrp;
  },

  /** An item as people read it: the name, and the code beside it only when the name is not the code. */
  itemWords(line) {
    const name = line.item_name || line.item_code;
    return `${this.esc(name)}${line.item_code && line.item_code !== name ? ` <span class="cell-muted">${this.esc(line.item_code)}</span>` : ""}`;
  },

  async render(container) {
    const links = this.links(false);
    container.innerHTML = `
      <div class="page-header page-header-row">
        <div>
          <h1>Plan to RFQ</h1>
          <p>Every open plan line the ERP sent, from the sync and the MRP run through the store check and the purchase
             request to the quotation request waiting for a buyer.</p>
        </div>
        ${links ? `<div class="page-actions">${links}</div>` : ""}
      </div>
      <div id="ptStatus"></div>
      <div id="ptKpis"></div>
      <div id="ptStrip"></div>
      <div id="ptBody">${UI.loadingState(5, "Loading the plan lines…")}</div>`;

    const canReadStock = typeof Auth !== "undefined" && Auth.can("stock.view");
    const canReadRfqs = typeof Auth !== "undefined" && ["rfq.create", "rfq.send", "po.approve"].some((code) => Auth.can(code));
    const [plan, shortages, rfqs] = await Promise.allSettled([
      API.getJSON("/api/trace/plan"),
      canReadStock ? API.getJSON("/api/shortages") : Promise.resolve(null),
      canReadRfqs ? API.getJSON("/api/rfqs") : Promise.resolve(null),
    ]);
    if (!document.getElementById("ptBody")) return; // the person has already gone to another page
    if (plan.status !== "fulfilled") {
      const error = plan.reason;
      document.getElementById("ptBody").innerHTML = error && error.status === 403
        ? UI.noAccess({ what: "the plan", error })
        : UI.errorState({
          title: "The plan could not load",
          text: (error && error.detail) || "Reload the page to try again. The plan comes from the ERP connection and the MRP runs.",
        });
      return;
    }
    this.lines = plan.value.lines || [];
    this.asOf = plan.value.as_of || "";
    const shortageRows = shortages.status === "fulfilled" && Array.isArray(shortages.value) ? shortages.value : null;
    this.shortages = shortageRows ? shortageRows.length : 0;
    this.rfqs = rfqs.status === "fulfilled" ? rfqs.value || [] : [];
    this.drawStatus();
    this.drawStrip();
    this.drawKpis(!!shortageRows, rfqs.status === "fulfilled");
    this.draw();
  },

  /** The page's point first: how many plan lines wait on a person, and who. */
  drawStatus() {
    const box = document.getElementById("ptStatus");
    if (!box) return;
    if (!this.lines.length) {
      box.innerHTML = "";
      return;
    }
    const waiting = this.lines.filter((line) => line.state === "waiting" || line.state === "blocked");
    const names = [...new Set(waiting.map((line) => line.waiting_on).filter(Boolean))];
    const text = waiting.length
      ? `${plural(waiting.length, "plan line")} of ${this.lines.length} ${waiting.length === 1 ? "waits" : "wait"} on a person${names.length ? `: ${names.slice(0, 3).join(", ")}${names.length > 3 ? ` and ${names.length - 3} more` : ""}` : ""}.`
      : "Every plan line has reached the quotation request; nothing waits on a person.";
    box.innerHTML = `<p class="u-strong u-mb-3" role="status">${this.esc(text)}</p>`;
  },

  /** Where the first plan line that still waits stands: its seven stages, with who it waits on. */
  drawStrip() {
    const box = document.getElementById("ptStrip");
    if (!box) return;
    const active = this.lines.find((line) => line.state !== "done") || this.lines[0];
    if (!active) {
      box.innerHTML = "";
      return;
    }
    const stages = (active.stages || []).map((st) => {
      const state = st.state === "done" ? "done" : st.state === "blocked" ? "blocked" : st.key === active.stage ? "current" : st.state === "waiting" ? "waiting" : "todo";
      return {
        name: st.name || planStageName(st.key),
        meta: st.who || "",
        state,
        current: st.key === active.stage,
        href: st.href,
      };
    });
    box.innerHTML = UI.card({
      title: "Active plan line",
      sub: `<span class="doc-no">${this.esc(active.plan_no)}</span> · ${this.itemWords(active)} · ${this.esc(formatQty(active.qty))} ${this.esc(active.uom)} · due ${formatDate(active.need_by)} · <span data-label="location">${UI.label("location", "Place")}</span> ${this.esc(active.location_code)}`,
      actions: UI.pill(`Step ${this.stepOf(active)} of ${(active.stages || []).length}`, "info", { dot: false }),
      body: `${UI.stageStrip({ stages, bare: true, label: `Stages of plan line ${active.plan_no}`, note: this.lineNote(active) })}`,
    });
  },

  stepOf(line) {
    const index = (line.stages || []).findIndex((st) => st.key === line.stage);
    return index >= 0 ? index + 1 : (line.stages || []).length;
  },

  lineNote(line) {
    const stage = (line.stages || []).find((st) => st.key === line.stage) || {};
    if (line.state === "done") return "the quotation request is out; nothing waits on a person";
    if (line.state === "blocked") return `${this.esc(line.stage_name)} is blocked${line.waiting_on ? ` for ${this.esc(line.waiting_on)}` : ""}`;
    const detail = stage.detail ? ` · ${this.esc(stage.detail)}` : stage.action ? ` · next: ${this.esc(stage.action)}` : " · nothing waits on a person";
    return `${this.esc(line.stage_name)}${line.waiting_on ? ` · waiting for ${this.esc(line.waiting_on)}` : ""}${detail}`;
  },

  drawKpis(shortagesKnown, rfqsKnown) {
    const box = document.getElementById("ptKpis");
    if (!box) return;
    if (!this.lines.length) {
      box.innerHTML = "";
      return;
    }
    const waiting = this.lines.filter((line) => line.state === "waiting" || line.state === "blocked").length;
    const names = [...new Set(this.lines.filter((line) => line.state !== "done" && line.waiting_on).map((line) => line.waiting_on))];
    const sent = this.rfqs.filter((r) => r.status === "sent");
    const due = sent.map((r) => r.due_date).filter(Boolean).sort()[0];
    const cards = [
      UI.kpi({ label: "Plan lines", value: String(this.lines.length), sub: this.asOf ? `Open as of ${formatDate(this.asOf)}` : "Open plan lines" }),
      UI.kpi({
        label: "Waiting on a person",
        value: String(waiting),
        sub: names.length ? `${names[0]}${names.length > 1 ? ` and ${names.length - 1} more` : ""}` : "nobody: all at the RFQ",
        tone: waiting ? "warning" : "success",
      }),
      shortagesKnown
        ? UI.kpi({ label: "Shortages", value: String(this.shortages), sub: "short lines the store confirmed", href: "#/shortages" })
        : "",
      rfqsKnown
        ? UI.kpi({ label: "Quotations out", value: String(sent.length), sub: due ? `the next reply is due ${formatDate(due)}` : "none waiting for a reply", href: "#/rfqs" })
        : "",
    ].filter(Boolean);
    box.innerHTML = `<div class="stat-grid">${cards.join("")}</div>`;
  },

  draw() {
    const box = document.getElementById("ptBody");
    if (!box) return;
    if (!this.lines.length) {
      box.innerHTML = `<div class="card">${UI.emptyState({
        title: "No plan line yet: sync the ERP, then run MRP.",
        text: "The plan comes from the ERP connection; the MRP run turns it into what to make and what to buy.",
        actions: this.links(true),
        icon: "ti-route",
      })}</div>`;
      return;
    }
    const states = ["all", "waiting", "blocked", "done"];
    const count = (key) => (key === "all" ? this.lines.length : this.lines.filter((line) => line.state === key).length);
    box.innerHTML = `
      <div class="card">
        <div class="card-head">
          <div>
            <h2 class="card-title">Plan lines</h2>
            <p class="card-sub" id="ptSummary">${this.summary()}</p>
          </div>
        </div>
        <div class="card-body">
          <div class="filter-bar" role="group" aria-label="Filter the plan lines">
            <label class="table-search"><i class="ti ti-search" aria-hidden="true"></i><span class="sr-only">Search the plan lines</span>
              <input id="ptSearch" type="search" placeholder="Plan line, item code or name" autocomplete="off"></label>
            ${states.map((key) => `<button type="button" class="chip${this.filter === key ? " is-on" : ""}" data-filter="${key}" aria-pressed="${this.filter === key}">${key === "all" ? "All" : key[0].toUpperCase() + key.slice(1)} <span class="cell-muted">${count(key)}</span></button>`).join("")}
          </div>
          <div class="table-wrap" id="ptTable"></div>
        </div>
      </div>`;
    document.getElementById("ptSearch").addEventListener("input", () => this.table());
    box.querySelectorAll("[data-filter]").forEach((chip) => chip.addEventListener("click", () => {
      this.filter = chip.dataset.filter;
      document.querySelectorAll("[data-filter]").forEach((el) => {
        el.classList.toggle("is-on", el.dataset.filter === this.filter);
        el.setAttribute("aria-pressed", String(el.dataset.filter === this.filter));
      });
      this.table();
    }));
    this.table();
  },

  summary() {
    const waiting = this.lines.filter((line) => line.state === "waiting" || line.state === "blocked").length;
    const done = this.lines.filter((line) => line.state === "done").length;
    return `${plural(this.lines.length, "plan line")}, ${done} at the RFQ${waiting ? `, ${waiting} waiting on a person` : ""}`;
  },

  matching() {
    const needle = (document.getElementById("ptSearch")?.value || "").trim().toLowerCase();
    return this.lines.filter((line) => {
      if (this.filter !== "all" && line.state !== this.filter) return false;
      if (!needle) return true;
      return [line.plan_no, line.item_code, line.item_name, line.location_code, line.stage_name]
        .some((value) => String(value || "").toLowerCase().includes(needle));
    });
  },

  table() {
    const box = document.getElementById("ptTable");
    if (!box) return;
    const lines = this.matching();
    const summary = document.getElementById("ptSummary");
    if (summary) summary.textContent = lines.length === this.lines.length ? this.summary() : `${plural(lines.length, "plan line")} of ${this.lines.length}`;
    if (!lines.length) {
      box.innerHTML = `<div class="empty-state">No plan line matches that filter.</div>`;
      return;
    }
    const stages = this.lines[0].stages || [];
    box.innerHTML = `<table class="data-table">
      <thead><tr><th>Plan line</th>${stages.map((st) => `<th>${this.esc(st.name || planStageName(st.key))}</th>`).join("")}</tr></thead>
      <tbody>${lines.map((line) => this.row(line)).join("")}</tbody>
    </table>`;
    if (typeof Trace !== "undefined") Trace.wire(box);
  },

  row(line) {
    const tone = { done: "done", waiting: "waiting", blocked: "blocked", todo: "draft" };
    const cells = (line.stages || []).map((st) => {
      const state = ["done", "waiting", "blocked", "todo"].includes(st.state) ? st.state : "todo";
      const word = state === "waiting" ? (st.key === line.stage ? "current" : "waiting") : PLAN_STATE_WORDS[state];
      const inner = `${UI.pill(word, state === "waiting" ? "waiting" : tone[state])}
        ${st.who ? `<div class="cell-muted">${this.esc(st.who)}</div>` : st.at ? `<div class="cell-muted">${formatDate(st.at)}</div>` : ""}`;
      return `<td${st.no ? ' class="u-nowrap"' : ""}>${st.href ? `<a href="${this.esc(st.href)}" style="color:inherit;text-decoration:none;">${inner}</a>` : inner}</td>`;
    }).join("");
    // the record of each stage sits under the plan line, each number whole: never cut by a column's width
    const seen = new Set();
    const records = (line.stages || [])
      .filter((st) => {
        if (!st.no || st.key === "erp" || seen.has(st.no)) return false;
        seen.add(st.no);
        return true;
      })
      .map((st) => `<a class="doc-no" href="${this.esc(st.href || "#/plan-tracker")}" title="${this.esc(st.name || planStageName(st.key))}">${this.esc(st.no)}</a>`)
      .join(" ");
    const trace = typeof Trace !== "undefined"
      ? `<div class="u-text-sm">${Trace.link("plan", line.plan_no, "Trace")}</div>`
      : "";
    return `<tr>
      <td>${UI.pill(line.state === "done" ? "complete" : line.state === "blocked" ? "blocked" : "in progress", line.state === "done" ? "done" : line.state === "blocked" ? "blocked" : "waiting")}
        <div class="doc-no u-strong">${this.esc(line.plan_no)}</div>
        <div>${this.itemWords(line)}</div>
        <div class="cell-muted">${this.esc(formatQty(line.qty))} ${this.esc(line.uom)} · due ${formatDate(line.need_by)}</div>
        <div class="cell-muted"><span data-label="location">${UI.label("location", "Place")}</span> <span class="doc-no">${this.esc(line.location_code)}</span></div>
        ${records ? `<div class="cell-muted">${records}</div>` : ""}
        ${trace}</td>
      ${cells}
    </tr>`;
  },
};
