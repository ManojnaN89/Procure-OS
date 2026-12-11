/**
 * Reports (#/reports): Spend, Savings (with the savings opportunities), Supplier delivery, Time to order, Spend under
 * contract and Team (workload, stuck items, buyer performance). One chart each, drawn from the server's figures
 * (/api/manager/*, platform/manager_api.py); nothing is calculated here. The tab, period and plant stay in the address.
 * Analysis tables (ui/STANDARDS.md): compact money with the exact amount on hover and no Next step column. Where a row had
 * a button (Assign, Reassign, Remind) the row opens a panel that holds it, so who does what is unchanged.
 */
const ManagerReportsView = {
  TABS: [["spend", "Spend"], ["savings", "Savings"], ["suppliers", "Supplier delivery"], ["cycle", "Time to order"],
    ["compliance", "Spend under contract"], ["team", "Team"]],
  PERIODS: [["fy", "This financial year"], ["90", "Last 90 days"], ["custom", "Custom"]],
  TEAM: [["workload", "Workload"], ["stuck", "Stuck"], ["performance", "Buyer performance"]],

  async render(container, params = {}) {
    this.container = container;
    const first = this.TABS.find(([key]) => key === params.report)?.[0] || "spend";
    this.state = { report: first, team: this.TEAM.find(([key]) => key === params.team)?.[0] || "workload",
      period: params.period || "fy", start: params.start || "", end: params.end || "", plant: params.plant || "", spend: "suppliers",
      // the dashboard's Escalated deliveries figure opens its own list (?stuck=escalated)
      stuck: params.stuck === "escalated" ? "escalated" : "all" };
    let plants = [];
    try { plants = await API.getJSON("/api/manager/reports/plants"); } catch (error) {
      container.innerHTML = error.status === 403 ? UI.noAccess({ what: "reports", error }) : UI.errorState({ title: "The reports could not load" });
      return;
    }
    this.plants = plants;
    container.innerHTML = `<div class="mgr-page">
      <header class="page-header mgr-head"><h1>Reports</h1></header>
      <div class="cx-tabs mgr-tabs" role="tablist" aria-label="Reports">${this.TABS.map(([key, label]) =>
        `<button type="button" role="tab" data-report="${key}" aria-selected="${key === first}" class="${key === first ? "is-active" : ""}">${escapeHtml(label)}</button>`).join("")}</div>
      <form class="mgr-filters" data-filters novalidate></form>
      <div data-report-body aria-live="polite"></div></div>`;
    container.querySelector(".mgr-tabs").addEventListener("click", (event) => {
      const tab = event.target.closest("[data-report]");
      if (!tab || tab.dataset.report === this.state.report) return;
      this.state.report = tab.dataset.report;
      this.paintTabs();
      Router.rememberFilters({ report: this.state.report, team: this.state.report === "team" ? this.state.team : null });
      this.load();
    });
    this.paintFilters();
    this.load();
  },

  paintTabs() {
    this.container.querySelectorAll("[data-report]").forEach((tab) => {
      const on = tab.dataset.report === this.state.report;
      tab.classList.toggle("is-active", on);
      tab.setAttribute("aria-selected", String(on));
    });
  },

  filtered() {
    return this.state.report !== "team"; // the team views are as of today, and buyer performance is the last 90 days
  },

  paintFilters() {
    const form = this.container.querySelector("[data-filters]");
    form.hidden = !this.filtered();
    if (form.hidden) return;
    const s = this.state;
    form.innerHTML = `${UI.filterSelect({ label: "Period", name: "period", options: this.PERIODS, value: s.period })}
      ${UI.filterSelect({ label: "Plant", name: "plant", options: [["", "All plants"], ...this.plants.map((p) => [p.code, p.name])], value: s.plant })}
      <span class="mgr-custom" ${s.period === "custom" ? "" : "hidden"}>${UI.filterDateField({ label: "From", name: "start", value: s.start })}
      ${UI.filterDateField({ label: "To", name: "end", value: s.end })}</span>`;
    const read = () => {
      const values = Object.fromEntries(new FormData(form));
      if (values.period === "custom") {
        values.start = UI.filterDate(values.start || "");
        values.end = UI.filterDate(values.end || "");
        if (!values.start || !values.end) return null;
      } else { delete values.start; delete values.end; }
      return values;
    };
    UI.bindFilters(form, {
      read,
      onChange: (values) => {
        Object.assign(this.state, { period: values.period, plant: values.plant || "", start: values.start || "", end: values.end || "" });
        Router.rememberFilters({ period: values.period, plant: values.plant || null, start: values.start || null, end: values.end || null });
        form.querySelector(".mgr-custom").hidden = values.period !== "custom";
        return this.load();
      },
    });
    form.addEventListener("change", (event) => {
      if (event.target.name === "period") form.querySelector(".mgr-custom").hidden = event.target.value !== "custom";
    });
  },

  query() {
    const s = this.state;
    const q = new URLSearchParams({ period: s.period });
    if (s.plant) q.set("plant", s.plant);
    if (s.period === "custom" && s.start && s.end) { q.set("start", s.start); q.set("end", s.end); }
    return q.toString();
  },

  async load() {
    const turn = Router.turn;
    const body = this.container.querySelector("[data-report-body]");
    const key = this.state.report;
    this.paintFilters();
    body.innerHTML = UI.loadingState(3, "Loading…");
    try {
      const draw = this[key === "team" ? "team" : key];
      await draw.call(this, body);
    } catch (error) {
      if (Router.turn !== turn || !body.isConnected) return;
      body.innerHTML = error.status === 403 ? UI.noAccess({ what: "this report", error })
        : error.status === 422 ? UI.callout("warning", "", escapeHtml(error.detail || "Check the dates.")) : UI.errorState({ title: "This report could not load" });
    }
  },

  // ---- helpers -------------------------------------------------------------------------------------------------------

  card({ title, count, note = "", actions = "", body, cls = "" }) {
    return `<section class="card mgr-card ${cls}"><header class="mgr-card-head"><h2>${escapeHtml(title)}${count == null ? "" : ` <span class="mgr-count">${count}</span>`}</h2>
      ${note ? `<span class="mgr-muted">${escapeHtml(note)}</span>` : ""}${actions}</header><div class="mgr-card-body">${body}</div></section>`;
  },

  /** Sorting on every table the page drew (the ones with their own opener are bound where they are drawn). */
  bind(host) {
    host.querySelectorAll(".suite-table-scroll").forEach((scroll) => {
      if (scroll.dataset.bound) return;
      scroll.dataset.bound = "1";
      UI.bindTable(scroll, {});
    });
  },

  money: (value) => UI.compactMoney(value),
  monthName: (key) => new Date(`${key}-01T00:00:00Z`).toLocaleString("en-IN", { month: "short", timeZone: "UTC" }).replace("Sept", "Sep"),
  table(label, columns, rows, { total = null, open = false, worklist = false } = {}) {
    const html = UI.dataTable({ label, columns, rows, open, worklist, empty: "Nothing to show for this period" });
    if (!total) return html;
    return html.replace("</table>", `<tfoot><tr class="mgr-total">${columns.map(({ key, numeric }) =>
      `<td${numeric ? ' class="num"' : ""}>${total[key] ?? ""}</td>`).join("")}</tr></tfoot></table>`);
  },
  legend(items) {
    return `<span class="mgr-legend">${items.map(([colour, label]) => `<span><i style="background:${colour}"></i>${escapeHtml(label)}</span>`).join("")}</span>`;
  },
  empty(text) {
    return UI.recordEmpty(text);
  },

  // ---- spend ---------------------------------------------------------------------------------------------------------

  async spend(body) {
    const data = await API.getJSON(`/api/manager/reports/spend?${this.query()}`);
    const draw = () => {
      const by = this.state.spend;
      const rows = data[by];
      const noun = by === "suppliers" ? "Supplier" : "Category";
      const chart = ManagerKit.hbar({ label: `Spend by ${noun.toLowerCase()}`, format: this.money,
        rows: rows.map((r) => ({ label: r.label, value: Number(r.amount), muted: r.label.startsWith("Other") })) });
      const table = this.table(`Spend by ${noun.toLowerCase()}`, [{ key: "name", label: noun }, { key: "spend", label: "Spend", numeric: true },
        { key: "share", label: "Share of spend", numeric: true }],
        rows.map((r) => ({ key: r.label, cells: { name: UI.tableText(r.label), spend: UI.moneyCell(r.amount), share: r.share == null ? "—" : `${r.share}%` } })));
      body.innerHTML = `${this.card({ title: `Spend by ${noun.toLowerCase()}`, actions: ManagerKit.seg(
        [{ key: "suppliers", label: "Supplier" }, { key: "categories", label: "Category" }], by, "Spend by"), body: chart })}
        <div class="card mgr-table-card">${table}</div>`;
      body.querySelector(".mgr-seg").addEventListener("click", (event) => {
        const pick = event.target.closest("[data-seg]");
        if (pick && pick.dataset.seg !== by) { this.state.spend = pick.dataset.seg; draw(); }
      });
      this.bind(body);
    };
    draw();
  },

  // ---- savings -------------------------------------------------------------------------------------------------------

  async savings(body) {
    const data = await API.getJSON(`/api/manager/reports/savings?${this.query()}`);
    const net = Number(data.net);
    const how = "(contract or last price − PO price) × quantity received, before GST, net of increases";
    const headline = `<section class="card mgr-headline"><div class="mgr-muted" title="${escapeHtml(how)}">Net savings, before GST</div>
      <div class="mgr-big${net < 0 ? " is-danger" : ""}" title="${escapeHtml(UI.wholeMoney(data.net))}">${escapeHtml(UI.compactMoney(data.net))}</div>
      ${Number(data.standard_gap) ? `<div class="mgr-muted mgr-aside">Not counted: ${escapeHtml(UI.compactMoney(data.standard_gap))} against standard prices (no price history)</div>` : ""}</section>`;
    const chart = this.card({ title: "Net savings by month", body: ManagerKit.columns({ label: "Net savings by month", format: this.money,
      points: data.months.map((m) => ({ label: this.monthName(m.month), value: Number(m.amount) })) }) });
    const rows = data.opportunities.map((o) => ({
      key: o.key,
      cells: {
        kind: UI.tableText(o.kind_label), subject: UI.tableText(o.subject), spend: UI.moneyCell(o.spend),
        saving: o.saving == null ? '<span class="mgr-muted" title="' + escapeHtml(o.how) + '">—</span>' : `<span title="${escapeHtml(o.how)}">${UI.moneyCell(o.saving)}</span>`,
        with: o.assigned_to ? escapeHtml(UI.you(o.assigned_to)) : '<span class="mgr-muted">Not assigned</span>',
      },
    }));
    const opportunities = this.card({ title: "Savings opportunities", count: rows.length, cls: "mgr-flush", body: this.table("Savings opportunities", [
      { key: "kind", label: "Opportunity" }, { key: "subject", label: "Item or supplier" }, { key: "spend", label: "Spend (12 months)", numeric: true },
      { key: "saving", label: "Possible saving", numeric: true }, { key: "with", label: "Assigned to", width: 140 }], rows, { open: true }) });
    body.innerHTML = headline + chart + opportunities;
    const scroll = body.querySelector(".mgr-flush .suite-table-scroll");
    if (scroll) {
      scroll.dataset.bound = "1";
      UI.bindTable(scroll, { onOpen: (key, opener) => this.opportunityPanel(body, data, key, opener) });
    }
    this.bind(body);
  },

  /** The panel of one opportunity: the figures, and Assign for a person who may (it was the row's button). */
  opportunityPanel(host, data, key, opener) {
    const o = data.opportunities.find((row) => row.key === key);
    if (!o) return;
    const panel = UI.openPreview(host, {
      id: "mgr-opportunity-panel", title: o.subject, status: FinKit.status(o.assigned_to ? `With ${o.assigned_to}` : "Not assigned"),
      facets: [["Opportunity", escapeHtml(o.kind_label)], ["Spend (12 months)", UI.moneyCell(o.spend)],
        ["Possible saving", o.saving == null ? "—" : UI.moneyCell(o.saving)]],
      items: o.how ? `<p>${escapeHtml(o.how)}</p>` : "", itemsLabel: "How the saving is worked out",
      footer: !o.assigned_to && Auth.can("team.reassign") ? `<button type="button" class="btn btn-primary" data-assign="${escapeHtml(o.key)}">Assign</button>` : "",
    }, { opener });
    panel.querySelector("[data-assign]")?.addEventListener("click", () => this.assign(o, data.buyers, panel));
  },

  async assign(opportunity, buyers, panel = null) {
    const saving = opportunity.saving ? ` Possible saving ${UI.compactMoney(opportunity.saving)} over 12 months.` : "";
    const done = await ManagerKit.ask({
      title: "Assign to a buyer", sub: `${opportunity.kind_label} · ${opportunity.subject}`, confirm: "Assign",
      fields: [
        { name: "to", label: "Buyer", type: "choice", required: true, first: true,
          options: buyers.map((b) => ({ value: b.code, label: b.name, note: `${b.waiting} ${b.waiting === 1 ? "item" : "items"} waiting` })) },
        { name: "note", label: "Note", type: "area", value: `Please review and plan the sourcing.${saving}` },
      ],
      submit: (values) => ManagerKit.post("/api/manager/opportunities/assign", { key: opportunity.key, ...values }),
    });
    if (done) { panel?.querySelector("[data-close-panel]")?.click(); UI.toast("Assigned. The buyer has a task.", "success"); this.load(); }
  },

  // ---- suppliers -----------------------------------------------------------------------------------------------------

  async suppliers(body) {
    const data = await API.getJSON(`/api/manager/reports/suppliers?${this.query()}`);
    const target = Number(data.target);
    const rows = data.rows.filter((r) => r.on_time != null);
    const chart = ManagerKit.hbar({ label: "On-time delivery", format: (v) => `${Math.round(v * 10) / 10}%`, max: 100, target,
      rows: rows.map((r) => ({ label: r.name, value: Number(r.on_time), tone: Number(r.on_time) >= target ? "" : "warning" })) });
    const note = this.legend([["var(--color-chart-1)", "At or above target"], ["var(--color-warning)", "Below target"]])
      + `<span class="mgr-muted">Dashed line: target ${target}%</span>`;
    const bar = (value, tone, mark, label) => value == null ? "—" : `<span class="mgr-used">${ManagerKit.cellBar({ value, tone, mark, label })}<span class="mgr-pct">${value}%</span></span>`;
    const table = this.table("Supplier delivery", [{ key: "name", label: "Supplier" }, { key: "on", label: "On-time %", sort: false, width: 200 },
      { key: "rej", label: "Rejection %", sort: false, width: 200 }, { key: "n", label: "Deliveries", numeric: true }, { key: "late", label: "Late deliveries", numeric: true }],
      data.rows.map((r) => ({ key: r.code, cells: { name: UI.tableText(r.name),
        on: bar(r.on_time, Number(r.on_time) >= target ? "" : "warning", target, `${r.on_time}% on time`),
        rej: bar(r.rejection, "", null, `${r.rejection}% rejected`), n: String(r.deliveries), late: String(r.late) } })));
    body.innerHTML = this.card({ title: "On-time delivery", actions: `<span class="mgr-legend-row">${note}</span>`, body: chart })
      + `<div class="card mgr-table-card">${table}</div>`;
    this.bind(body);
  },

  // ---- time from request to PO ---------------------------------------------------------------------------------------

  async cycle(body) {
    const data = await API.getJSON(`/api/manager/reports/cycle?${this.query()}`);
    const chart = ManagerKit.line({ label: "Time to order, typical working days", format: (v) => (Math.round(v * 10) / 10).toFixed(1),
      points: data.months.map((m) => ({ label: this.monthName(m.month), value: m.median == null ? null : Number(m.median) })) });
    const note = data.median == null ? "" : `Typical ${data.median} working days over ${plural(data.orders, "order")}`;
    const table = this.table("By month", [{ key: "month", label: "Month" }, { key: "orders", label: "Orders", numeric: true },
      { key: "median", label: "Typical days", numeric: true }],
      data.months.filter((m) => m.orders).map((m) => ({ key: m.month, cells: { month: UI.month(m.month), orders: String(m.orders), median: m.median } })));
    body.innerHTML = this.card({ title: "Time to order, typical", note: note || "Typical working days per month (the median)", body: chart })
      + `<div class="card mgr-table-card">${table}</div>`;
    this.bind(body);
  },

  // ---- contract compliance -------------------------------------------------------------------------------------------

  async compliance(body) {
    const data = await API.getJSON(`/api/manager/reports/compliance?${this.query()}`);
    const chart = ManagerKit.stacked({ label: "Spend under contract and outside it", format: this.money,
      points: data.months.map((m) => ({ label: this.monthName(m.month), a: Number(m.on), b: Number(m.off), note: m.share == null ? "" : `${Math.round(Number(m.share))}%` })) });
    const rows = data.months.filter((m) => m.share != null).map((m) => ({ key: m.month, cells: { month: UI.month(m.month),
      spend: UI.moneyCell(String(Number(m.on) + Number(m.off))), on: UI.moneyCell(m.on), off: UI.moneyCell(m.off), share: `${m.share}%` } }));
    const total = { month: "All spend", spend: UI.moneyCell(String(Number(data.on) + Number(data.off))), on: UI.moneyCell(data.on), off: UI.moneyCell(data.off),
      share: data.share == null ? "—" : `${data.share}%` };
    const table = this.table("By month", [{ key: "month", label: "Month" }, { key: "spend", label: "Spend", numeric: true },
      { key: "on", label: "Under contract", numeric: true }, { key: "off", label: "Outside contract", numeric: true }, { key: "share", label: "Under contract %", numeric: true }],
      rows, { total: rows.length ? total : null });
    body.innerHTML = this.card({ title: "Spend under contract and outside it", actions: this.legend([["var(--color-chart-1)", "Under contract"], ["#E8B05A", "Outside contract"]]), body: chart })
      + `<div class="card mgr-table-card">${table}</div>`;
    this.bind(body);
  },

  // ---- team ----------------------------------------------------------------------------------------------------------

  async team(body) {
    const turn = Router.turn;
    const stuck = await API.getJSON("/api/manager/team/stuck");
    // what waits for this person is in Approvals, not here (owner, 11 Dec): their own items and their own decisions leave the list
    await ApprovalsFeed.refresh();
    const mine = new Set(ApprovalsFeed.rows.flatMap((row) => [row.ref, row.doc_no]));
    stuck.rows = stuck.rows.filter((r) => UI.you(r.with) !== "you" && !mine.has(r.ref) && !mine.has(r.doc));
    this.stuckData = stuck;
    const seg = ManagerKit.seg(this.TEAM.map(([key, label]) => ({ key, label, count: key === "stuck" ? stuck.rows.length : null })), this.state.team, "Team");
    body.innerHTML = `<div class="mgr-teamseg">${seg}</div><div data-team-body></div>`;
    body.querySelector(".mgr-seg").addEventListener("click", (event) => {
      const pick = event.target.closest("[data-seg]");
      if (!pick || pick.dataset.seg === this.state.team) return;
      this.state.team = pick.dataset.seg;
      body.querySelectorAll(".mgr-seg [data-seg]").forEach((b) => b.setAttribute("aria-pressed", String(b === pick)));
      Router.rememberFilters({ team: this.state.team });
      this.paintFilters();
      this.teamBody(body);
    });
    if (Router.turn === turn) this.teamBody(body);
  },

  async teamBody(body) {
    const host = body.querySelector("[data-team-body]");
    host.innerHTML = UI.loadingState(3, "Loading…");
    try {
      await this[`team_${this.state.team}`](host);
    } catch (error) {
      host.innerHTML = error.status === 403 ? UI.noAccess({ what: "this view", error }) : UI.errorState({ title: "This view could not load" });
    }
  },

  initials: (name) => name.split(/\s+/).map((w) => w[0]).slice(0, 2).join("").toUpperCase(),
  person(name) {
    return `<span class="mgr-person"><span class="mgr-avatar" aria-hidden="true">${escapeHtml(this.initials(name))}</span>${escapeHtml(name)}</span>`;
  },

  async team_workload(host) {
    const data = await API.getJSON("/api/manager/team/workload");
    const rows = data.groups.flatMap((g) => g.people.map((p) => ({
      key: p.code, group: `${g.label} · ${g.people.length}`,
      cells: { person: g.key === "roles" ? escapeHtml(this.roleWords(p.name)) : this.person(p.name), role: this.roleWords(p.role), waiting: String(p.waiting),
        overdue: p.overdue ? `<span class="mgr-danger">${p.overdue}</span>` : "0", oldest: String(p.oldest) },
    })));
    const t = data.total;
    const columns = [{ key: "person", label: "Person" }, { key: "role", label: "Role" }, { key: "waiting", label: "Items waiting", numeric: true },
      { key: "overdue", label: "Overdue", numeric: true }, { key: "oldest", label: "Longest wait (days)", numeric: true }];
    host.innerHTML = `<div class="card mgr-table-card">${UI.dataTable({ label: "Workload", columns, rows, open: true, empty: "Nobody has open purchase work" })}</div>`;
    const table = host.querySelector("[data-suite-table]");
    table.insertAdjacentHTML("beforeend", `<tfoot><tr class="mgr-total"><td>Total</td><td></td><td class="num">${t.waiting}</td><td class="num">${t.overdue}</td><td class="num">${t.oldest}</td></tr></tfoot>`);
    UI.bindTable(host, { onOpen: (key, opener) => this.personPanel(host, key, opener) });
    host.querySelector(".suite-table-scroll").dataset.bound = "1";
  },

  async personPanel(host, code, opener) {
    const id = "mgr-person-panel";
    const panel = UI.openPreview(host, { id, title: "Open purchase work", body: UI.skeletonRows(4, "Loading") }, { opener });
    try {
      const data = await API.getJSON(`/api/manager/team/person/${encodeURIComponent(code)}`);
      if (!panel.isConnected) return;
      const figs = [["Items waiting", data.waiting], ["Overdue", data.overdue], ["Longest wait (days)", data.oldest]];
      UI.refreshPanel(panel, { id, title: data.name, body: `<p class="mgr-sub">${escapeHtml(data.group === "Not with a person" ? "Waiting for this role" : data.group.replace(/s$/, "") + " · open purchase work")}</p>
        <div class="mgr-figs is-three">${figs.map(([label, value]) => `<div class="mgr-fig"><span>${escapeHtml(label)}</span><strong>${value}</strong></div>`).join("")}</div>
        ${data.items.length ? ManagerBudgetsView.small([["Number"], ["What"], ["Stage"], ["Waiting", true]], data.items.map((i) => [
          i.link ? `<a href="${escapeHtml(i.link)}">${escapeHtml(i.ref)}</a>` : escapeHtml(i.ref), escapeHtml(i.what),
          `<span class="${i.overdue ? "mgr-danger" : ""}">${escapeHtml(i.stage)}</span>`, plural(i.age, "day")]), "Open purchase work") : UI.recordEmpty("Nothing is waiting.")}` });
    } catch (error) {
      if (panel.isConnected) panel.querySelector(".suite-side-body").innerHTML = UI.errorState({ title: "This could not load" });
    }
  },

  /** The role names the screens show: the plant has Operations and Finance, not a Store or an AP desk. */
  ROLE_WORDS: { Store: "Operations", "Store team": "Operations", AP: "Finance" },
  roleWords(name) { return this.ROLE_WORDS[name] || name; },

  /** An invoice is named by our number (PI-…), never the supplier's own; the server's `ref` is ours. */
  stuckDoc(r) { return r.kind === "invoice" ? r.ref : r.doc; },

  stuckRow(r, oldest) {
    const key = `${r.kind}:${r.ref}`;
    const doc = this.stuckDoc(r);
    const who = this.roleWords(r.with);
    const bar = ManagerKit.cellBar({ value: r.age, max: oldest, tone: r.late ? "danger" : "", label: plural(r.age, "working day") });
    return {
      key, values: { age: r.age, since: r.since },
      cells: {
        doc: r.link ? `<a class="suite-cell-text" href="${escapeHtml(r.link)}" title="${escapeHtml(doc)}">${escapeHtml(doc)}</a>` : UI.tableText(doc),
        what: UI.tableText(r.what, "", `${r.what}${r.next ? " · " + r.next : ""}`),
        with: UI.tableText(who, "", `${who}${r.role ? " · " + this.roleWords(r.role) : ""}`),
        since: r.since ? String(r.since).slice(0, 10) : "—",
        // the bar and the day count sit together under "Stuck for (days)", red once the item is late
        age: `<span class="mgr-stuckfor${r.late ? " is-late" : ""}" title="${escapeHtml(plural(r.age, "working day"))}">${bar}<span>${escapeHtml(r.age)}</span></span>`,
        actions: UI.nextStep(r.action === "reassign" && Auth.can("team.reassign") ? "Reassign" : "Remind",
          { data: { stuckAct: key }, aria: `${r.action === "reassign" ? "Reassign" : "Remind"} ${doc}` }),
      },
    };
  },

  async team_stuck(host) {
    const data = this.stuckData;
    const escalated = data.escalated || [];
    const oldest = Math.max(1, ...data.rows.map((r) => r.age));
    const draw = () => {
      const view = this.state.stuck === "escalated" ? null : data.rows;
      const chips = ManagerKit.seg([{ key: "escalated", label: "Escalated deliveries", count: escalated.length },
        { key: "all", label: "All", count: data.rows.length }], this.state.stuck, "Stuck items");
      host.innerHTML = view ? this.card({ title: "Stuck items", count: view.length, actions: chips, cls: "mgr-flush", body: this.table("Stuck items", [
        { key: "doc", label: "Document", type: "doc" }, { key: "what", label: "What is stuck" }, { key: "with", label: "With", width: 130 },
        { key: "since", label: "Since", type: "date" }, { key: "age", label: "Stuck for (days)", type: "count", width: 150 }, UI.nextStepColumn()],
        view.map((r) => this.stuckRow(r, oldest)), { open: true, worklist: true }) })
        : this.card({ title: "Escalated deliveries", count: escalated.length, actions: chips, cls: "mgr-flush", body: this.escalatedTable(escalated) });
      host.querySelector(".mgr-seg").addEventListener("click", (event) => {
        const pick = event.target.closest("[data-seg]");
        if (pick && pick.dataset.seg !== this.state.stuck) {
          this.state.stuck = pick.dataset.seg;
          Router.rememberFilters({ stuck: this.state.stuck === "escalated" ? "escalated" : null });
          draw();
        }
      });
      const scroll = host.querySelector(".mgr-flush .suite-table-scroll");
      if (scroll && view) {
        scroll.dataset.bound = "1";
        UI.bindTable(scroll, { onOpen: (key, opener) => this.stuckPanel(host, data, view.find((r) => `${r.kind}:${r.ref}` === key), opener) });
        // the Action button does what the panel's does: Reassign for a buyer's order, Remind for the rest
        scroll.addEventListener("click", (event) => {
          const button = event.target.closest("[data-stuck-act]");
          if (!button) return;
          event.stopPropagation();
          const r = view.find((row) => `${row.kind}:${row.ref}` === button.dataset.stuckAct);
          if (r?.action === "reassign" && Auth.can("team.reassign")) void this.reassign(r, data.buyers);
          else if (r) void this.remind(r, button);
        }, true);
      }
      this.bind(host);
    };
    draw();
  },

  /** The order lines the dashboard's Escalated deliveries figure counts: 3 or more working days late, or holding up a build. */
  escalatedTable(lines) {
    return this.table("Escalated deliveries", [
      { key: "po", label: "Order", width: 170 }, { key: "item", label: "Item" }, { key: "supplier", label: "Supplier", width: 200 },
      { key: "buyer", label: "Buyer", width: 140 }, { key: "due", label: "Due", width: 90 }, { key: "late", label: "Working days late", numeric: true, width: 140 }],
    lines.map((l) => ({
      key: `${l.po_no}:${l.line_no}`,
      values: { due: l.due || "", late: l.days_late },
      cells: {
        po: ManagerKit.docLink(l.po_no), item: UI.tableText(`Line ${l.line_no} · ${l.item}`), supplier: UI.tableText(l.supplier),
        buyer: escapeHtml(l.buyer || "—"), due: l.due ? escapeHtml(UI.listDate(l.due)) : "—",
        late: l.days_late ? String(l.days_late) : `<span class="mgr-muted" title="Holding up a production order that starts soon">Not yet due</span>`,
      },
    })));
  },

  /** The panel of one stuck item: what is wrong and who has it, with Reassign or Remind for a person who may (they were the row's button). */
  stuckPanel(host, data, r, opener) {
    if (!r) return;
    const mayReassign = r.action === "reassign" && Auth.can("team.reassign");
    const panel = UI.openPreview(host, {
      id: "mgr-stuck-panel", title: this.stuckDoc(r), status: r.late ? FinKit.status("Late", { act: true, tone: "blocked" }) : "",
      facets: [["With", escapeHtml(this.roleWords(r.with))], ["Role", escapeHtml(this.roleWords(r.role))], ["Waiting", plural(r.age, "working day")]],
      items: `<p>${escapeHtml(r.what)}</p>${r.next ? `<p class="mgr-muted">${escapeHtml(r.next)}</p>` : ""}`, itemsLabel: "What is stuck",
      href: r.link || "",
      footer: mayReassign ? `<button type="button" class="btn btn-primary" data-reassign="${escapeHtml(`${r.kind}:${r.ref}`)}">Reassign</button>`
        : r.action === "remind" ? `<button type="button" class="btn btn-primary" data-remind="${escapeHtml(`${r.kind}:${r.ref}`)}">Remind</button>` : "",
    }, { opener });
    panel.querySelector("[data-reassign]")?.addEventListener("click", () => this.reassign(r, data.buyers, panel));
    panel.querySelector("[data-remind]")?.addEventListener("click", (event) => this.remind(r, event.currentTarget));
  },

  async reassign(row, buyers, panel = null) {
    const done = await ManagerKit.ask({
      title: `Reassign ${row.doc}`, sub: `${row.what.replace(/\.$/, "")} · now ${UI.withWho(row.with, { lower: true })}`, confirm: "Reassign",
      fields: [
        { name: "to", label: "Buyer", type: "choice", required: true, first: true,
          options: buyers.map((b) => b.code === row.buyer ? { value: b.code, label: b.name, note: "current", disabled: true }
            : { value: b.code, label: b.name, note: `${b.waiting} ${b.waiting === 1 ? "item" : "items"} waiting` }) },
        { name: "reason", label: "Reason", type: "area", required: true },
        ...(row.sent ? [{ name: "owner_only", label: "", type: "check", required: true, hint: "Only the owner changes. The supplier is sent nothing." }] : []),
      ],
      submit: (values) => ManagerKit.post("/api/manager/team/reassign", { kind: row.doc_kind, no: row.doc, ...values }),
    });
    if (done) {
      panel?.querySelector("[data-close-panel]")?.click();
      UI.toast(`${row.doc} reassigned.`, "success");
      this.team(this.container.querySelector("[data-report-body]"));
    }
  },

  async remind(row, button) {
    button.disabled = true;
    try {
      const { told } = await ManagerKit.post("/api/manager/team/remind", { kind: row.kind, ref: row.ref });
      UI.toast(`Reminder sent to ${told.join(", ")}.`, "success");
    } catch (error) {
      UI.toast(error.detail || "The reminder could not be sent.", "error");
      button.disabled = false;
    }
  },

  async team_performance(host) {
    const data = await API.getJSON("/api/manager/team/performance?period=90");
    const best = (key) => Math.max(0, ...data.rows.map((r) => Math.abs(Number(r[key] ?? 0))));
    const cell = (value, text, key, tone = "") => value == null ? "—" : `<div class="mgr-metric"${key === "savings" ? ` title="${escapeHtml(UI.wholeMoney(value))}"` : ""}>${escapeHtml(text)}
      ${ManagerKit.cellBar({ value: Math.max(0, Number(value)), max: key === "pct" ? 100 : best(key) || 1, tone, label: text })}</div>`;
    const rows = data.rows.map((r) => ({ key: r.code, cells: { buyer: this.person(r.name), issued: cell(r.issued, String(r.issued), "issued"),
      days: cell(r.median_days, r.median_days ?? "", "median_days"), savings: cell(r.savings, UI.compactMoney(r.savings), "savings"),
      ontime: cell(r.on_time, `${r.on_time}%`, "pct"), quotes: cell(r.quotes, r.quotes ?? "", "quotes") } }));
    const t = data.team;
    const total = { buyer: "Team", issued: String(t.issued), days: t.median_days ?? "—", savings: UI.moneyCell(t.savings), ontime: t.on_time == null ? "—" : `${t.on_time}%`, quotes: t.quotes ?? "—" };
    host.innerHTML = this.card({ title: "Buyer performance", note: data.label, cls: "mgr-flush", body: this.table("Buyer performance", [
      { key: "buyer", label: "Buyer" }, { key: "issued", label: "Orders placed" }, { key: "days", label: "Time to order (typical days)" },
      { key: "savings", label: "Savings (net)" }, { key: "ontime", label: "Orders on time" }, { key: "quotes", label: "Quotes per request" }], rows, { total }) });
    this.bind(host);
  },
};

Router.register("reports", ManagerReportsView);
