/**
 * Exceptions: one list of everything that is stuck and needs a person (blocked invoices, goods without an order,
 * services not confirmed, approvals past their reminder, decisions waiting, supply promised too late, held stock),
 * nearest deadline first, with the reason, who must act, what they do next, and its working-day age. Rows with no
 * deadline come after them, oldest first. The server shows only the rows this person's roles may see and marks the
 * ones they may act on; a row is closed on its own screen, or here where the case itself is the action (re-check,
 * reassign, close, run a failed job again).
 *
 * Dates are compared with the server's as_of date. Case writes remain on their service routes.
 */
const ExceptionsView = {
  rows: [],
  all: [],
  asOf: "",

  esc(value) {
    return escapeText(value);
  },

  async render(container) {
    const { menu, params = {} } = Router.context || {};
    this.areaPage = menu?.key === "exceptions";
    if (this.areaPage) return this.renderAreas(container, params);
    this.approvalsPage = menu?.key === "approvals";
    this.kind = params.kind || "";
    this.mine = params.mine == null ? !this.failedJobs && !Auth.can("invoice.match", "payment.view") : params.mine === "true";
    this.caseRef = params.caseRef || "";
    this.taskId = this.caseRef ? params.taskId : null;
    this.listHref = window.location.hash || "#/exceptions";
    this.all = [];
    this.rows = [];
    this.tableBinding = null;
    const actions = [
      this.approvalsPage ? '<a class="btn" href="#/decisions">Approvals</a>' : "",
      this.failedJobs ? "" : '<button class="btn" type="button" data-exception-export>Export</button>',
    ].join("");
    container.innerHTML = ConfigUI.header(this.failedJobs ? "Background jobs" : "Exceptions",
      actions, "") + `
      ${this.failedJobs ? '<div data-exception-summary></div>' : ""}
      ${this.failedJobs ? '<div data-job-schedule class="u-mt-3"></div>' : ""}
      ${this.approvalsPage ? `<div class="dash-kit" data-approval-exceptions>${UI.skeletonRows(2, "Loading decisions")}</div>` : ""}
      <section class="u-mt-3" id="excCard" aria-label="${this.failedJobs ? "Jobs needing review" : "Open cases"}">
        <div class="buying-list-tools" id="excFilters">
          <div id="excKinds"></div>
          <div class="table-toolbar"><label class="u-row"><input type="checkbox" id="excMine"${this.mine ? " checked" : ""}> Mine</label>
            <label class="table-search"><span class="sr-only">Search cases</span><input type="search" id="excSearch" placeholder="Search cases"></label></div>
        </div>
        <p class="sr-only" id="excSummary" role="status"></p>
        <div id="excList" class="card u-mt-3 control-wrap-table">${UI.skeletonRows(6, "Loading exceptions")}</div>
      </section>`;
    const card = container.querySelector("#excCard");
    container.querySelector("[data-exception-export]")?.addEventListener("click", () => {
      const keys = [...card.querySelectorAll("#excList tbody tr:not([hidden])")].map((tr) => tr.dataset.rowKey);
      const rows = keys.map((key) => this.rows[Number(key)]).filter(Boolean);
      ConfigUI.exportRows("exceptions", ["Case", "Document", "Reason", "Next step", "Owner", "Working days", "Amount"],
        rows.map((row) => [row.kind_title, row.record_no || row.ref, UI.displayText(this.reason(row)), row.next_step, this.owner(row), row.age_days, row.amount]));
    });
    const search = card.querySelector("#excSearch");
    search.value = params.excSearch || "";
    this.search = search.value;
    UI.bindSearch(search, (value) => {
      this.search = value;
      Router.rememberFilters({ excSearch: value || null });
      this.tableBinding?.search(value);
    });
    card.querySelector("#excMine").addEventListener("change", (event) => {
      this.mine = event.target.checked;
      Router.rememberFilters({ mine: String(this.mine) });
      this.apply();
    });
    UI.bindFilterChips(card.querySelector("#excKinds"), (key) => {
      this.kind = key;
      Router.rememberFilters({ kind: key || null });
      this.apply();
      [...card.querySelectorAll("#excKinds [data-filter-key]")]
        .find((button) => button.dataset.filterKey === key)?.focus();
    });
    if (this.approvalsPage) container.querySelector("[data-approval-exceptions]").onclick = (event) =>
      DashKit.preview(event, container, { onDecision: () => void this.load() });
    await this.load();
    if (this.caseRef && card.isConnected && this.rows.length === 1) this.preview(card, this.rows[0]);
    if (this.failedJobs && card.isConnected) await this.jobSchedule(container);
    if (this.failedJobs && params.taskId && card.isConnected) {
      const job = this.all.find((row) => row.kind === "job_failed" && String(row.task_id) === String(params.taskId));
      if (job) this.preview(card, job);
      else card.insertAdjacentHTML("afterbegin", UI.recordEmpty("This job is no longer waiting for review."));
    }
  },

  async renderAreas(container, params) {
    this.kind = params.kind || "";
    this.mine = params.mine === "true";
    this.area = params.area || "";
    this.waiting = ["0", "3", "8"].includes(params.waiting) ? params.waiting : "";
    this.caseRef = params.caseRef || "";
    this.taskId = this.caseRef ? params.taskId : null;
    this.listHref = window.location.hash || "#/exceptions";
    this.rows = [];
    container.innerHTML = UI.pageHeader({ title: "Exceptions" }) + `
      <section id="excCard" class="exception-page" aria-label="Open cases">
        <div data-exception-areas></div>
        <div class="exception-filters" data-exception-filters hidden>
          <div data-exception-scope>${UI.filterChips({ label: "Case scope", items: [
            { key: "all", label: "All", active: !this.mine }, { key: "mine", label: "Mine", active: this.mine },
          ] })}</div>
          <div data-exception-area-filter></div>
          ${UI.filterSelect({ label: "Waiting", name: "waiting", value: this.waiting, options: [
            ["", "Any"], ["0", "0-2 working days"], ["3", "3-7 working days"], ["8", "8+ working days"],
          ] })}
          <span id="excSummary" role="status"></span>
        </div>
        <div id="excList" class="card">${UI.skeletonRows(6, "Loading exceptions")}</div>
      </section>`;
    const card = container.querySelector("#excCard");
    const setArea = (area) => {
      this.area = area;
      Router.rememberFilters({ area: area || null });
      this.applyAreas(card);
    };
    UI.bindFilterChips(card.querySelector("[data-exception-scope]"), (key) => {
      this.mine = key === "mine";
      Router.rememberFilters({ mine: String(this.mine) });
      this.applyAreas(card);
    });
    card.addEventListener("change", (event) => {
      const { name, value } = event.target;
      if (name === "area") setArea(value);
      if (name === "waiting") {
        this.waiting = value;
        Router.rememberFilters({ waiting: value || null });
        this.applyAreas(card);
      }
    });
    card.addEventListener("click", (event) => {
      const tile = event.target.closest("[data-exception-area]");
      if (tile) setArea(this.area === tile.dataset.exceptionArea ? "" : tile.dataset.exceptionArea);
      const button = event.target.closest("[data-exception-record]");
      if (button) this.preview(card, this.rows[Number(button.dataset.exceptionRecord)], button);
    });
    await this.load();
    if (this.caseRef && card.isConnected && this.rows.length === 1) this.preview(card, this.rows[0]);
  },

  async load() {
    const box = document.getElementById("excList");
    if (!box) return;
    const approvalBox = document.querySelector("[data-approval-exceptions]");
    const personal = approvalBox ? DashKit.approvals(API) : null;
    if (personal) void personal.then((queue) => {
      if (!approvalBox.isConnected) return;
      approvalBox.innerHTML = DashKit.section({ title: "Your Decisions",
        context: queue.items.length || !queue.error ? plural(queue.items.length, "decision") : "",
        body: DashKit.workList({ rows: queue.items.map((item) => ({ record: item.record, item: item.doc?.title,
          badge: item.kind_label, reason: item.detail || item.what, owner: item.owner,
          decisionId: item.identity, amount: item.value == null ? "" : DashKit.inr(DashKit.paise(item.value)),
          href: item.link?.startsWith("#/") ? item.link : "#/decisions", action: "Review decision" })),
          error: queue.error, empty: "No decisions are waiting for you" }) });
    });
    let data;
    try {
      data = await API.getJSON("/api/exceptions");
    } catch (error) {
      if (box.isConnected) box.innerHTML = error && error.status === 403
        ? UI.noAccess({ what: "the exceptions" })
        : UI.errorState({ title: "The exceptions could not load", text: "Reload the page to try again." });
      return;
    }
    if (document.getElementById("excList") !== box) return;
    if (personal) {
      const queue = await personal;
      if (!box.isConnected) return;
      const decisions = new Set(queue.items.map((item) => item.link));
      const decisionCases = new Set(["approval", "invoice_authorise", "invoice_approve", "proposal"]);
      data = { ...data, rows: (data.rows || []).filter((row) => !decisions.has(row.link) &&
        (queue.error || !decisionCases.has(row.kind))) };
    }
    this.all = data.rows || [];
    this.asOf = data.as_of;
    this.kinds = data.kinds || [];
    if (this.areaPage) {
      this.areas = data.areas || [];
      this.drawAreaFilters(box.closest("#excCard"));
      return;
    }
    this.apply();
  },

  drawAreaFilters(card) {
    const counts = new Map(this.areas.map(({ key }) => [key, { count: 0, oldest: 0, late: 0 }]));
    for (const row of this.areaCandidates()) {
      const tile = counts.get(row.area);
      tile.count++;
      tile.oldest = Math.max(tile.oldest, row.age_days);
      if (!row.tone) tile.late = Math.max(tile.late, row.age_days); // a case only waiting for something never turns the tile red
    }
    card.querySelector("[data-exception-areas]").innerHTML = UI.kpiRow(this.areas.map(({ key, title }) => {
      const { count, oldest, late } = counts.get(key);
      return `<button class="kpi exception-tile" type="button" data-exception-area="${this.esc(key)}" aria-pressed="false">
        <span class="kpi-label">${this.esc(title)}</span><span class="kpi-value">${count}</span>
        <span class="kpi-sub" data-tone="${this.ageTone(late)}">${count ? `oldest ${plural(oldest, "day")}` : "—"}</span></button>`;
    }), "Cases by area");
    if (!counts.has(this.area)) this.area = "";
    const filters = card.querySelector("[data-exception-filters]");
    filters.querySelector("[data-exception-area-filter]").innerHTML = UI.filterSelect({
      label: "Area", name: "area", value: this.area, options: [["", "All"], ...this.areas.map(({ key, title }) => [key, title])],
    });
    filters.hidden = false;
    this.applyAreas(card);
  },

  areaCandidates() {
    return this.all.filter((row) => (!this.kind || row.kind === this.kind) && (!this.caseRef || row.ref === this.caseRef)
      && (!this.taskId || String(row.task_id) === this.taskId));
  },

  ageTone(age) {
    return age >= 8 ? "danger" : age >= 3 ? "warning" : "neutral";
  },

  /** A case the server calls neutral (goods awaited, nothing wrong) keeps that tone whatever its age. */
  rowTone(row) {
    return row.tone || this.ageTone(row.age_days);
  },

  applyAreas(card) {
    this.rows = this.areaCandidates().filter((row) => (!this.mine || row.mine) && (!this.area || row.area === this.area)
      && (!this.waiting || this.rowTone(row) === { "0": "neutral", "3": "warning", "8": "danger" }[this.waiting]));
    card.querySelector('select[name="area"]').value = this.area;
    card.querySelectorAll("[data-exception-area]").forEach((tile) => {
      tile.setAttribute("aria-pressed", String(tile.dataset.exceptionArea === this.area));
    });
    card.querySelectorAll("[data-exception-scope] [data-filter-key]").forEach((button) => {
      button.setAttribute("aria-pressed", String((button.dataset.filterKey === "mine") === this.mine));
    });
    card.querySelector("#excSummary").textContent = plural(this.rows.length, "case");
    card.querySelector("#excList").innerHTML = this.areaTable();
  },

  areaTable() {
    const groups = new Map(this.areas.map(({ key }) => [key, []]));
    this.rows.forEach((row, index) => groups.get(row.area).push({ row, index }));
    const sections = this.areas.map(({ key, title }) => {
      const entries = groups.get(key);
      if (!entries.length) return "";
      entries.sort((a, b) => b.row.age_days - a.row.age_days);
      return `<tbody><tr class="exception-group"><th scope="rowgroup" colspan="6">${this.esc(title)}
        <span>${entries.length}</span></th></tr>${entries.map(({ row, index }) => this.areaRow(row, index)).join("")}</tbody>`;
    }).join("");
    return `<div class="exception-table-wrap"><table class="exception-table" aria-label="Open cases">
      <thead><tr>${["Case", "What is wrong", "Cause", "Owner", "Waiting", "Next step"].map((heading) =>
        `<th scope="col">${heading}</th>`).join("")}</tr></thead>${sections}</table></div>
      ${this.rows.length ? "" : UI.emptyState({ title: "No matching cases", compact: true })}`;
  },

  areaRow(row, index) {
    const cause = { supplier: "External · supplier", bank: "External · bank" }[row.party] || "Internal · our team";
    const candidate = this.recordLink({ ...row, link: row.record_link || row.link });
    const hasRecord = candidate && (row.record_link || Router.resolve(candidate).id || /[?&](?:proposal|taskId)=/.test(candidate));
    const href = hasRecord ? candidate : "";
    const actionHref = row.action_link && this.recordLink({ ...row, link: row.action_link });
    const control = (label, cls, link) => link ? `<a class="${cls}" href="${this.esc(link)}">${this.esc(label)}</a>` :
      `<button type="button" class="${cls}" data-exception-record="${index}">${this.esc(label)}</button>`;
    const owner = DashKit.person(row.owner_name) || "Unassigned";
    const role = DashKit.person(row.owner_role);
    const action = row.action_link && !actionHref ? "Review case" : row.action_label;
    return `<tr>
      <td>${control(row.record_no || row.ref, "exception-number", href)}
        <div class="exception-sub">${this.esc(row.short_title || row.title || row.kind_title)}${row.amount == null ? "" : ` · ${this.esc(UI.money(row.amount, true))}`}</div></td>
      <td>${this.esc(UI.displayText(this.reason(row, row.issue || row.reason)))}</td>
      <td>${UI.pill(cause, cause.startsWith("Internal") ? "draft" : "info", { dot: false })}</td>
      <td>${this.esc(owner)}${role ? `<div class="exception-sub">${this.esc(role)}</div>` : ""}</td>
      <td><span class="exception-age" data-tone="${this.rowTone(row)}">${plural(row.age_days, "day")}</span></td>
      <td>${control(action, "btn btn-sm", actionHref || href)}</td></tr>`;
  },

  apply() {
    const box = document.getElementById("excList");
    if (!box) return;
    const scoped = this.mine ? this.all.filter((row) => row.mine) : this.all;
    this.kindChips(scoped);
    this.rows = scoped.filter((row) => (!this.kind || row.kind === this.kind) &&
      (!this.caseRef || row.ref === this.caseRef) && (!this.taskId || String(row.task_id) === this.taskId))
      .sort((a, b) => this.order(a, b));
    document.getElementById("excSummary").textContent = plural(this.rows.length, "case");
    // the jobs page lists its jobs above; the cases card shows only when a job needs review
    if (this.failedJobs) document.getElementById("excCard").hidden = !this.rows.length && !this.kind && !this.search;
    box.innerHTML = this.table();
    const sections = [...box.querySelectorAll("[data-exception-group]")];
    const bind = (root) => UI.bindTable(root, { onOpen: (key, opener) =>
      this.preview(document.getElementById("excCard"), this.rows[Number(key)], opener) });
    if (sections.length) {
      const bindings = sections.map(bind);
      this.tableBinding = { search: (query) => {
        sections.forEach((section, index) => {
          bindings[index].search(query);
          section.hidden = !section.querySelector("tbody tr:not([hidden])");
        });
        box.querySelector("[data-exception-empty]").hidden = sections.some((section) => !section.hidden);
      } };
    } else this.tableBinding = bind(box);
    this.tableBinding.search(this.search || "");
  },

  /** Cases with a deadline first, the least time left at the top; those without one follow, oldest first. */
  deadline(row) {
    const at = Date.parse((row.case || {}).due_at || "");
    return Number.isFinite(at) ? at : Infinity;
  },

  order(a, b) {
    const da = this.deadline(a);
    const db = this.deadline(b);
    if (da !== db) return da - db;
    return (Number(b.age_days) || 0) - (Number(a.age_days) || 0)
      || String(a.since || "").localeCompare(String(b.since || ""))
      || String(a.ref || "").localeCompare(String(b.ref || ""));
  },

  /** The deadline's date, compared with the server's own date (`as_of`) as text; no day count is worked out here. */
  dueDate(row) {
    const raw = String((row.case || {}).due_at || "").slice(0, 10);
    return /^\d{4}-\d{2}-\d{2}$/.test(raw) ? raw : "";
  },

  isOverdue(row) {
    const due = this.dueDate(row);
    return !!(row.case || {}).overdue || (!!due && !!this.asOf && due < String(this.asOf).slice(0, 10));
  },

  isToday(row) {
    return !!this.dueDate(row) && this.dueDate(row) === String(this.asOf || "").slice(0, 10);
  },

  dueCell(row) {
    const date = this.dueDate(row);
    return date ? UI.tableText(UI.date(date)) : "&mdash;";
  },

  /** A moment of the job schedule the short way ("11 Dec, 3:12 pm", the year only when it is not this year), India's clock. */
  jobWhen(value) {
    if (!value) return "—";
    const at = new Date(value);
    if (Number.isNaN(at.getTime())) return "—";
    const part = (options) => new Intl.DateTimeFormat("en-GB", { timeZone: "Asia/Kolkata", ...options }).format(at);
    const year = part({ year: "numeric" });
    const day = `${part({ day: "numeric", month: "short" })}${year === String(businessToday()).slice(0, 4) ? "" : ` ${year}`}`;
    return `${day}, ${part({ hour: "numeric", minute: "2-digit", hour12: true })}`;
  },

  /** The side panel of one job (grouped layout): its result, last run and next run. */
  jobPanel(host, row, opener) {
    const when = (value) => this.esc(this.jobWhen(value));
    const failed = row.status === "failed";
    UI.openPreview(host, {
      id: "job-preview", title: row.name || Terms.plain(row.kind), subtitle: this.esc(row.kind),
      status: UI.statusChip(row.status ? Terms.plain(row.status) : "Scheduled", failed ? "rejected" : row.status ? "approved" : "waiting"),
      groups: [{ label: "When", html: UI.panelRows([["Last run", row.last_run ? when(row.last_run) : "Not run yet"],
        ["Next run", row.next_run ? when(row.next_run) : "When needed"]]) },
      { label: "Result", html: UI.panelValue(this.esc(row.status ? Terms.plain(row.status) : "Waiting for its first run"),
        { note: failed ? "A failed job is retried; it stays in the list below until it is solved." : "" }) }],
      footer: '<button type="button" class="btn" data-panel-cancel>Close</button>',
    }, { opener });
  },

  async jobSchedule(container) {
    const host = container.querySelector("[data-job-schedule]");
    host.innerHTML = UI.loadingState(3, "Loading job schedule");
    try {
      const data = await API.getJSON("/api/admin/background-jobs");
      if (!host.isConnected) return;
      const names = {
        replenishment: "Replenishment", rfq_reminders: "Quote reminders", approval_remind: "Approval chasing",
        mailbox_poll: "Mailbox reading", delivery_reminders: "Delivery reminders", source_request: "Sourcing",
      };
      const priority = (key) => Object.keys(names).includes(key) ? Object.keys(names).indexOf(key) : Object.keys(names).length;
      const schedule = data.schedule.slice().sort((a, b) => priority(a.kind) - priority(b.kind));
      const activity = data.running_job_heartbeat ? `worker alive ${this.jobWhen(data.running_job_heartbeat)}`
        : data.last_job_run ? `last at ${this.jobWhen(data.last_job_run)}` : "none has run yet";
      const needs = (row) => row.status === "failed" || row.status === "queued";
      const sorted = schedule.slice().sort((a, b) => Number(needs(b)) - Number(needs(a)) || String(a.next_run || "9").localeCompare(String(b.next_run || "9")));
      const ranToday = (row) => Boolean(row.last_run) && new Date(row.last_run).toDateString() === new Date().toDateString();
      let view = "all";
      let query = "";
      const views = [["all", "All", () => true], ["needs", "Needs a look", needs], ["scheduled", "Scheduled", (row) => !row.status],
        ["today", "Ran today", ranToday]];
      host.innerHTML = UI.kpiRow([
        { label: "Failed today", value: data.failed, tone: data.failed ? "red" : "" },
        { label: "Waiting", value: data.waiting, sub: "queued to run" },
        { label: "Ran today", value: data.ran_today, sub: activity },
        { label: "Emails sent today", value: data.emails_sent_today },
      ], "Background job activity") + '<div data-job-toolbar></div><div class="card" data-job-table></div>';
      const draw = () => {
        const test = views.find(([key]) => key === view)[2];
        const lower = query.trim().toLowerCase();
        const rows = sorted.filter((row) => test(row) && (!lower || (row.name || row.kind).toLowerCase().includes(lower)));
        host.querySelector("[data-job-toolbar]").innerHTML = UI.listToolbar({
          chips: UI.filterChips({ label: "Job views", allFirst: true, items: views.map(([key, label, keep]) => ({ key, label, count: sorted.filter(keep).length, active: view === key })) }),
          search: `<label class="table-search"><i class="ti ti-search" aria-hidden="true"></i><span class="sr-only">Search jobs</span>
            <input type="search" placeholder="Job" value="${this.esc(query)}" data-job-search></label>`,
        }).replace("suite-list-toolbar", "suite-list-toolbar is-flat");
        host.querySelector("[data-job-table]").innerHTML = UI.dataTable({ label: "Background job schedule", worklist: true, open: true, empty: "No jobs match",
          columns: [{ key: "kind", label: "Job" }, { key: "last", label: "Last run", type: "date", width: 130 },
            { key: "next", label: "Next run", type: "date", width: 130 }, { key: "result", label: "Result", type: "status", width: 110 }, UI.nextStepColumn()],
          rows: rows.map((row) => ({ key: row.kind, cells: {
            kind: UI.tableText(row.name || Terms.plain(row.kind)), last: row.last_run ? this.esc(this.jobWhen(row.last_run)) : "Not run yet",
            next: row.next_run ? this.esc(this.jobWhen(row.next_run)) : "When needed",
            result: row.status ? UI.statusChip(Terms.plain(row.status), "rejected", { act: needs(row) }) : "Scheduled",
            actions: UI.nextStep("View", { data: { rowOpen: "" }, aria: `View ${row.name || Terms.plain(row.kind)}` }),
          } })) });
        UI.bindFilterChips(host.querySelector("[data-job-toolbar]"), (key) => { view = key; draw(); });
        UI.bindSearch(host.querySelector("[data-job-search]"), (value) => { query = value; draw(); host.querySelector("[data-job-search]").focus(); });
        UI.bindTable(host.querySelector(".suite-table-scroll"), { onOpen: (key, opener) => {
          const row = schedule.find((entry) => entry.kind === key);
          if (row) this.jobPanel(host, row, opener);
        } });
      };
      draw();
    } catch (error) {
      if (host.isConnected) host.innerHTML = UI.errorState({ title: "Job schedule unavailable", text: error.detail, compact: true });
    }
  },

  kindChips(rows) {
    const counts = new Map();
    for (const row of rows) {
      const entry = counts.get(row.kind) || { label: row.kind_title, count: 0 };
      entry.count += 1;
      counts.set(row.kind, entry);
    }
    if (this.kind && !counts.has(this.kind)) {
      const selected = this.kinds.find((kind) => kind.key === this.kind);
      if (selected) counts.set(selected.key, { label: selected.title, count: 0 });
    }
    document.getElementById("excKinds").innerHTML = UI.filterChips({ label: "Case type", items: [
      { key: "", label: "All", count: rows.length, active: !this.kind },
      ...[...counts].map(([key, entry]) => ({ key, ...entry, active: this.kind === key })),
    ] });
  },

  severity(row) {
    if (this.isOverdue(row) || ["invoice", "job_failed", "payment_failed", "held_stock", "need_at_risk", "late_supply"].includes(row.kind)) return "blocking";
    if (this.isToday(row) || ["approval", "proposal", "invoice_authorise", "invoice_approve", "receipt_excess", "inspection",
      "order", "stock_check_unconfirmed", "unordered", "tds_to_confirm", "return_outcome"].includes(row.kind)) return "decision";
    return "watch";
  },

  status(row) {
    if (row.kind === "job_failed") {
      const status = row.case?.job?.status || "failed";
      return UI.statusChip(Terms.plain(status), status === "failed" ? "blocked" : "waiting");
    }
    return this.isOverdue(row) ? UI.statusChip("Overdue", "blocked") :
      this.isToday(row) ? UI.statusChip("Due today", "waiting") : UI.statusChip("Open", "info");
  },

  owner(row) {
    return DashKit.person(row.case?.assignee_name) || DashKit.person(row.owner) || "Unassigned";
  },

  reason(row, reason = row.reason) {
    return row.kind === "held_stock" ? String(reason || "").replace(/\b(\d+\.\d+)\s+of\b/g,
      (_, quantity) => `${formatQty(quantity)} of`) : reason;
  },

  labelAction(row) {
    if (row.kind === "job_failed") return row.mine && Auth.can("admin.settings")
      && row.case?.job?.status !== "queued" ? "Retry now" : "Review job";
    return ({
      approval: "Review approval", proposal: "Decide", invoice: "Review invoice", invoice_authorise: "Authorise",
      invoice_approve: "Decide", unordered: /raise the order/i.test(row.next_step) ? "Make order" : "Review receipt",
      order: /change/i.test(row.reason) ? "Review change" : "Review order", po_ack_overdue: "Follow up",
      demand: "Review change", late_supply: "Review delay", service: "Review service",
      stock_check_unconfirmed: "Review stock check", inspection: "Inspect", held_stock: "Review hold",
      rfq_no_response: "Review replies", rfq_no_quotes: "Review RFQ", bank: "Review bank change",
    })[row.kind] || (this.failedJobs ? "Review job" : "Review case");
  },

  recordLink(row) {
    const path = /^#\/([^/?]+)/.exec(row.link || "")?.[1];
    if (!path || path === "exceptions" || Router.resolve?.(row.link)?.restricted) return "";
    const catalog = document.getElementById("navCatalog")?.content;
    const route = [...(catalog?.querySelectorAll("[data-route]") || [])].find((item) => item.dataset.route === path);
    if (Nav.permits(route?.dataset.needs)) return row.link;
    return "";
  },

  table() {
    const columns = [
      { key: "case", label: this.failedJobs ? "Job" : "What is stuck" },
      { key: "next", label: "Next step" },
      { key: "owner", label: "Owner" },
      { key: "age", label: "Age", width: 86, numeric: true },
      { key: "actions", label: "Action", sort: false, width: 118 },
    ];
    const rows = this.rows.map((row, index) => ({
      key: index,
      values: { case: row.reason || row.kind_title, age: row.age_days },
      cells: {
            case: UI.recordButton(row.case?.job?.title || row.title || row.kind_title, row.record_no || row.ref)
          + (this.reason(row) ? `<div class="cell-muted">${UI.documentText(UI.displayText(this.reason(row), { wholeMoney: true }))}</div>` : "")
          + (this.caseInsight(row) ? UI.insight({ summary: this.caseInsight(row) }) : "")
          + `<div class="case-row-status">${this.status(row)}</div>`,
        next: UI.tableText(UI.displayText(row.next_step) || "—"),
        owner: UI.tableText(this.owner(row)) + (row.mine ? " " + UI.pill("You", "info") : ""),
        age: row.age_days == null ? "&mdash;" : UI.tableText(`${row.age_days} d`, "num"),
        actions: `<button type="button" class="btn btn-sm" data-row-open>${this.labelAction(row)}</button>`,
      },
    }));
    const render = (label, entries) => UI.dataTable({ label, columns, rows: entries,
      minWidth: 630, open: true, empty: this.failedJobs ? "No jobs need review" : "No matching cases" });
    if (this.failedJobs || !rows.length) return render(this.failedJobs ? "Jobs needing review" : "Open cases", rows);
    const groups = [["blocking", "Blocking work", "blocked"], ["decision", "Waiting on a decision", "waiting"], ["watch", "Watch", "info"]];
    return groups.map(([key, label, tone]) => {
      const entries = rows.filter((row) => this.severity(this.rows[row.key]) === key);
      return entries.length ? `<section data-exception-group aria-label="${label}">
        <div class="card-body">${UI.statusChip(`${label} · ${entries.length}`, tone)}</div>
        ${render(label, entries)}</section>` : "";
    }).join("") + `<div data-exception-empty hidden>${UI.emptyState({ title: "No matching cases", compact: true })}</div>`;
  },

  caseInsight(row) {
    if (row.kind === "demand") return `An ERP demand update raised this case. ${row.next_step}`;
    if (row.kind === "late_supply" && row.amount != null) return `The supply check flagged ${UI.wholeMoney(row.amount)} of affected order value.`;
    return "";
  },

  previewOptions(row, result) {
    const c = row.case || {};
    const task = this.esc(c.task_id || row.task_id);
    const job = c.job;
    const isJob = row.kind === "job_failed";
    const retry = isJob && (!job || job.status === "failed") && Auth.can("admin.settings");
    const closeAction = c.outcomes ? "close" : row.kind === "email_failed" ? "email" : "";
    const button = (key, label, primary = false) =>
      `<button type="button" class="btn${primary ? " btn-primary" : ""}" data-case-action="${key}" data-task="${task}">${label}</button>`;
    const stop = row.kind === "autopilot_stop"; // the Autopilot keeps its own owner and step: only its retry is offered
    const canAct = row.mine && task && !result && !stop;
    const rerun = row.kind === "proposal" && row.mine && !result && /^Fix the cause, then retry/.test(row.next_step);
    const retryStop = stop && row.mine && !result && c.retry_log_id != null;
    const review = stop && row.mine && !result && c.need_id != null; // a typed request held as a possible repeat
    const actions = canAct || rerun || retryStop || review ? [
      review && button("allow", "Allow request", true),
      review && button("decline", "Decline"),
      rerun && button("rerun", "Retry", true),
      retryStop && button("retry", "Retry the stop", true),
      canAct && retry && button("requeue", "Run again", true),
      canAct && closeAction && button(closeAction, "Close case", !retry),
      canAct && button("recheck", "Check again", !retry && !closeAction && !rerun),
      canAct && button("reassign", "Reassign"),
    ].filter(Boolean).join("") : "";
    return {
      id: "excRecord", title: job?.title || row.title || row.kind_title, number: row.record_no || row.ref,
      href: isJob ? "" : this.recordLink(row),
      owner: result?.owner || this.owner(row), amount: row.amount == null ? "" : UI.money(row.amount, true),
      nextStep: result?.message || UI.displayText(row.next_step),
      status: result ? UI.statusChip(result.status, result.status === "Resolved" ? "done" : "info") : this.status(row),
      facets: [["Due", result?.due ? UI.date(result.due) : this.dueCell(row)],
        ["Open for", row.age_days == null ? "" : this.esc(plural(row.age_days, "working day"))]],
      ...(!isJob ? {
        items: "", insight: row.kind === "ai_handover" ? UI.insight({ summary: DashKit.text(row.reason) }) : "",
        activity: [{ title: "Case opened", date: row.since, detail: row.kind_title },
          ...(result ? [{ title: result.status, detail: result.message }] : [])],
      } : { activity: [{ title: "Job stopped", date: row.since, detail: row.reason }] }),
      body: (isJob ? UI.formSection("Job details", UI.facts([
        ["Status", this.esc(result?.status === "Queued" ? result.status : Terms.plain(job?.status || "failed"))],
        ["Attempts", this.esc(job?.attempts ?? "")],
      ]) + UI.recordEmpty(result?.status === "Queued" ? result.message : row.reason))
        : `<details class="more"><summary>Case details</summary><div>${UI.documentText(this.reason(row))}</div></details>`) + '<div data-exc-form></div>',
      footer: actions ? UI.decisionBar({ actions, note: '<span class="u-danger exc-row-error" role="status"></span>' }) : "",
    };
  },

  async preview(host, row, opener, onUpdate) {
    if (row.kind === "held_stock") {
      const match = /^HOLD-(\d+)$/.exec(row.ref);
      if (match) {
        const turn = Router.turn;
        try {
          const data = await API.getJSON("/api/inventory/holds");
          if (!host.isConnected || Router.turn !== turn) return;
          const hold = data.holds.find(({ id }) => String(id) === match[1]);
          if (hold) {
            ReturnsView.previewHold(host, hold, opener, () => onUpdate ? onUpdate() : this.load());
            return;
          }
        } catch {
          if (!host.isConnected || Router.turn !== turn) return;
        }
      }
    }
    const options = this.previewOptions(row);
    const panel = UI.openPreview(host, options, { opener });
    panel.onCaseUpdate = onUpdate;
    panel.addEventListener("click", async (event) => {
      const button = event.target.closest("[data-case-action]");
      if (!button) return;
      const action = button.dataset.caseAction;
      if (["reassign", "close", "email", "retry", "allow", "decline"].includes(action)) {
        await this.caseForm(button, row);
        return;
      }
      if (action === "rerun") {
        const id = String(row.ref).replace(/^Proposal /, "");
        const res = await this.send(button, `/api/admin/proposals/${encodeURIComponent(id)}/retry`, {});
        if (!res.ok || res.data?.execution !== "ok") {
          this.say(button, res.detail || DashKit.text(res.data?.result?.error) || "It did not go through again.");
          return;
        }
        await this.finish(button, row, { status: "Resolved", message: "It went through." });
        return;
      }
      const retry = action === "requeue";
      const res = await this.send(button, `/api/cases/${encodeURIComponent(button.dataset.task)}/${action}`, {});
      if (!res.ok) {
        this.say(button, res.detail || (retry ? "The job could not be queued." : "The case is still open."));
        return;
      }
      await this.finish(button, row, retry ? {
        status: "Queued", message: "The job is in the processing queue.", href: "#/audit-jobs/failed-jobs",
      } : { status: "Resolved", message: "The case was removed from Open cases." });
    });
    const no = row.ref?.match(UI.documentPattern())?.[0];
    if (!["job_failed", "held_stock"].includes(row.kind) && no && !no.startsWith("SC-") && Auth.can("track.view")) {
      void TrackView.previewData(no).then((data) => {
        if (!panel.isConnected || panel.querySelector("[data-exc-form]").children.length || panel.dataset.caseResult ||
            panel.querySelector(".suite-side button:disabled")) return;
        panel.caseDetails = data;
        UI.refreshPanel(panel, { ...options, items: data.items, activity: [...options.activity, ...data.activity],
          facets: [...options.facets, ...(data.facets || [])], insight: data.insight || options.insight });
        TrackView.bindItems(panel);
      }).catch((error) => {
        if (panel.isConnected && !panel.querySelector("[data-exc-form]").children.length && !panel.dataset.caseResult) {
          panel.querySelector("[data-exc-form]").innerHTML = UI.recordEmpty(error?.status === 403
            ? "Document details are restricted." : "Document details could not load.");
        }
      });
    }
  },

  async send(button, url, body) {
    const form = button.closest(".suite-side")?.querySelector("[data-exc-actions]");
    const controls = form ? [...form.querySelectorAll("button")] :
      [...button.closest(".suite-side").querySelectorAll("[data-case-action]")];
    controls.forEach((control) => { control.disabled = true; });
    try {
      const res = await API.postJSON(url, body);
      return { ...res, detail: typeof res.data?.detail === "string" ? res.data.detail : "" };
    } catch {
      return { ok: false };
    } finally {
      controls.forEach((control) => { control.disabled = false; });
    }
  },

  say(button, text) {
    const box = button.closest(".suite-side")?.querySelector(".exc-row-error");
    if (box) box.textContent = text;
    else UI.toast(text, "error");
  },

  async finish(button, row, result) {
    const panel = button.closest(".suite-side");
    const destination = result.href || this.recordLink(row) || window.location.hash || this.listHref;
    UI.actionToast({ number: row.record_no || row.ref, outcome: result.status.toLowerCase(), detail: result.message, href: destination });
    if (!panel?.isConnected) return;
    panel.dataset.caseResult = "true";
    const options = this.previewOptions(row, result);
    const details = panel.caseDetails;
    UI.refreshPanel(panel, details ? { ...options, items: details.items,
      activity: [...details.activity, ...options.activity], insight: details.insight || options.insight,
      facets: [...options.facets, ...(details.facets || [])],
    } : options);
    TrackView.bindItems(panel);
    if (panel.onCaseUpdate) await panel.onCaseUpdate(result);
    else {
      await this.load();
      const schedule = document.querySelector("[data-job-schedule]");
      if (this.failedJobs && schedule) await this.jobSchedule(schedule.parentElement);
    }
  },

  async caseForm(button, row) {
    const action = button.dataset.caseAction;
    const task = encodeURIComponent(button.dataset.task);
    const reassign = action === "reassign";
    const email = action === "email";
    const retry = action === "retry";
    const review = { allow: "Allow request", decline: "Decline" }[action];
    let candidates = [];
    if (reassign) {
      button.disabled = true;
      try {
        candidates = await API.getJSON(`/api/cases/${task}/candidates`);
      } catch {
        this.say(button, "The people who may take this case could not load. Try again.");
        return;
      } finally {
        button.disabled = false;
      }
      if (!button.isConnected) return;
      if (!candidates.length) {
        this.say(button, "Nobody else may take this case.");
        return;
      }
    }
    const dialog = button.closest(".suite-side");
    const host = dialog.querySelector("[data-exc-form]");
    const actions = dialog.querySelector(".suite-side-actions");
    const original = actions.querySelector(".decision-bar");
    const words = {
      reduced: "Order reduced", cancelled: "Order cancelled", kept_for_stock: "Kept for stock",
      expedited: "Supplier asked to deliver earlier", not_possible: "Earlier delivery unavailable", returned_to_stock: "Returned to stock",
      kept_for_production: "Kept for production", accepted_late: "Accepted late", bought_elsewhere: "Bought elsewhere",
    };
    const label = review || (reassign ? "Reassign" : retry ? "Retry the stop" : "Close case");
    const options = (row.case.note_needed || []).map((key) => words[key] || key.replaceAll("_", " ").toLowerCase());
    const fields = reassign ? `<label>Person<select name="person" id="excTo">${candidates.map((person) =>
      `<option value="${this.esc(person.user_id)}">${this.esc(person.name)}</option>`).join("")}</select></label>` : email || retry || review ? "" :
      `<label><span id="excOutcomeLabel">Outcome</span><select name="outcome" id="excOutcome" aria-labelledby="excOutcomeLabel">${row.case.outcomes.map((key) =>
        `<option value="${this.esc(key)}">${this.esc(words[key] || key.replaceAll("_", " "))}</option>`).join("")}</select></label>`;
    host.innerHTML = UI.formSection(label, `<form id="excActionForm" class="form-grid">
      ${fields}<label>${reassign || review ? "Reason" : email ? "How was the email handled?" : retry ? "Reason for the retry" : "Note"}
        <input name="note" id="excNote"${reassign || email || retry || review ? " required" : ""}></label>
      ${options.length ? `<small>Note required for ${this.esc(options.join(", "))}.</small>` : ""}
      <div class="u-danger u-text-sm" role="status"></div></form>`);
    original.hidden = true;
    actions.insertAdjacentHTML("afterbegin", `<div data-exc-actions>${UI.formActions({
      primary: `<button type="submit" form="excActionForm" class="btn btn-primary">${label}</button>`,
      secondary: '<button type="button" class="btn" data-case-cancel>Cancel</button>',
    })}</div>`);
    const controls = actions.querySelector("[data-exc-actions]");
    const form = host.querySelector("form");
    controls.querySelector("[data-case-cancel]").onclick = () => {
      host.replaceChildren();
      controls.remove();
      original.hidden = false;
      button.focus();
    };
    form.querySelector("select, input")?.focus();
    form.onsubmit = async (event) => {
      event.preventDefault();
      const note = form.elements.note.value.trim();
      const outcome = email ? "handled_otherwise" : form.elements.outcome?.value;
      const required = reassign || email || retry || review || (row.case.note_needed || []).includes(outcome);
      UI.fieldError(form.elements.note, required && !note ? "Add a short explanation." : "");
      if (required && !note) {
        form.elements.note.focus();
        return;
      }
      const url = review ? `/api/demand-lines/${encodeURIComponent(row.case.need_id)}/need-decision` : retry ? `/api/autopilot/stops/${task}/retry` : reassign ? `/api/cases/${task}/reassign` :
        email ? `/api/cases/${task}/close` : row.case.close_url || `/api/demand/cases/${task}/close`;
      const to = form.elements.person;
      const done = await this.send(controls.querySelector('[type="submit"]'), url,
        review ? { revision: row.case.revision, decision: action === "allow" ? "confirm" : "decline", reason: note } :
          retry ? { log_id: row.case.retry_log_id, reason: note } :
          reassign ? { to: to.value, reason: note } : { outcome, note });
      if (!done.ok) {
        form.querySelector("[role=status]").textContent = done.detail || "The case could not be updated. Try again.";
        return;
      }
      const owner = to?.selectedOptions[0]?.textContent;
      await this.finish(controls, row, review ? {
        status: "Resolved", message: action === "allow" ? "The request goes on to the store's stock check." : "The request is declined.",
      } : retry ? {
        status: "Queued", message: "The Autopilot will try this step again.",
      } : reassign ? {
        status: "Reassigned", owner, due: done.data?.due_at, message: `Assigned to ${owner}.`,
      } : { status: "Resolved", message: "The case was removed from Open cases." });
    };
  },
};
