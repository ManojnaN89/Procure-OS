const RuleDecisionsView = {
  title: "Rule decisions",
  path: "/rule-evaluations",
  indiaDay: new Intl.DateTimeFormat("sv-SE", {
    timeZone: "Asia/Kolkata", year: "numeric", month: "2-digit", day: "2-digit",
  }),
  ruleLabels: {
    price_threshold: "Price review", forward_buy: "Forward buying", approval: "Approval",
    buying_route: "Buying route", supplier_selection: "Supplier selection", touchless: "Touchless order",
    touchless_po: "Touchless order",
  },

  name(key) {
    return this.ruleLabels[key] || AuditList.words(key);
  },

  outcome(row) {
    const output = row.output || {};
    if (typeof output.goes_ahead === "boolean") return output.goes_ahead ? "Claim goes ahead" : "No claim";
    if (typeof output.recommended === "boolean") return output.recommended ? "Buy ahead" : "No forward buy";
    if (typeof output.route === "string") return AuditList.words(output.route);
    return "Rule evaluated";
  },

  reason(row) {
    const { why, reason } = row.output || {};
    if (typeof why === "string") return UI.displayText(why.replace(/\b\w+(?:_\w+)+\b/g, (word) => word.replaceAll("_", " ")));
    return typeof reason === "string" ? AuditList.words(reason) : "";
  },

  async render(container, params = {}) {
    const { id, key = "", search = "", start = "", end = "" } = params;
    if (id) return this.fullRecord(container, id);
    const shell = AuditList.mount(container, this.title, `
      ${UI.filterSelect({ label: "Rule", name: "key", value: key, options: [["", "All rules"]] })}
      ${AuditList.search("Case or item", "search", search)}
      ${FinanceDisplay.dateField({ label: "From", name: "start", value: start, optional: true })}
      ${FinanceDisplay.dateField({ label: "To", name: "end", value: end, optional: true })}`);
    if (!shell) return;
    const { form, results } = shell;
    let rows;
    try {
      rows = await API.getJSON(AuditList.base + this.path + "?limit=500");
    } catch (error) {
      if (results.isConnected) results.innerHTML = AuditList.error(error, this.title);
      return;
    }
    if (!results.isConnected) return;
    const rules = form.elements.key;
    AuditList.fill(rules, AuditList.options(rows, "key", (code) => this.name(code), key, "All rules"), key);
    const from = form.elements.start;
    const to = form.elements.end;
    const read = () => {
      const start = FinanceDisplay.readDate(from);
      const end = FinanceDisplay.readDate(to);
      if ((!start && from.value.trim()) || (!end && to.value.trim())) return null;
      if (start && end && start > end) {
        UI.fieldError(to, "Choose an end date on or after the start date.");
        return null;
      }
      return { key: rules.value, search: form.elements.search.value.trim(), start, end };
    };
    const update = (filters) => {
      const needle = (filters.search || "").toLowerCase();
      const matched = rows.filter((row) => {
        const day = row.at ? this.indiaDay.format(new Date(row.at)) : "";
        return (!filters.key || filters.key === row.key) && (!filters.start || day >= filters.start)
          && (!filters.end || day && day <= filters.end)
          && (!needle || [row.case_ref, row.input?.item_name, row.input?.item, this.outcome(row), this.reason(row)]
            .some((value) => String(value ?? "").toLowerCase().includes(needle)));
      });
      this.draw(container, results, matched);
    };
    UI.bindFilters(form, { panel: results, read, onChange: (filters) => {
      Router.rememberFilters(AuditList.params(filters));
      update(filters);
    } });
    update(read() || {});
  },

  draw(container, results, rows) {
    const columns = [{ key: "at", label: "When", width: 169 }, { key: "rule", label: "Rule", width: 178 },
      { key: "record", label: "Case or item", width: 140 }, { key: "decision", label: "Outcome" },
      { key: "actor", label: "Asked by", width: 108 }];
    results.innerHTML = UI.dataTable({ label: this.title, columns, minWidth: 725, open: true, empty: "No rule decisions",
      rows: rows.map((row) => {
        const outcome = this.outcome(row);
        const subject = row.input?.item_name || row.case_ref || row.input?.item;
        return { key: row.id, values: { at: row.at, decision: outcome }, cells: {
          at: UI.dateTime(row.at), rule: escapeHtml(this.name(row.key)), record: AuditList.record(subject),
          decision: UI.recordButton(outcome, this.reason(row)), actor: escapeHtml(AuditList.person(row.actor, row.actor_name)),
        } };
      }),
    });
    UI.bindTable(results, { onOpen: (id, opener) => {
      const row = rows.find((entry) => String(entry.id) === id);
      if (!row) return;
      return AuditList.preview(container, opener, {
        id: "audit-rule-detail", title: this.name(row.key), path: `${this.path}/${encodeURIComponent(id)}`,
        draw: (data) => ({ ...this.detail(data), href: this.href(id) }),
      });
    } });
  },

  href(id) { return `#/audit-jobs/rule-decisions/${encodeURIComponent(id)}`; },

  async fullRecord(container, id) {
    if (!Auth.can("audit.view")) { container.innerHTML = UI.noAccess({ what: "rule decisions" }); return; }
    const back = UI.backLink("#/audit-jobs/rule-decisions", "Rule decisions");
    container.innerHTML = back + UI.loadingState(3, "Loading rule decision");
    const turn = Router.turn;
    try {
      const row = await API.getJSON(`${AuditList.base}${this.path}/${encodeURIComponent(id)}`);
      if (turn !== Router.turn) return;
      const options = this.detail(row);
      container.innerHTML = back + UI.objectHeader({ title: this.name(row.key), ...options })
        + `<div class="doc-layout"><div class="doc-main">${UI.card({ title: "Rule evidence", body: options.items })}</div>
          <div class="doc-side">${options.insight}${UI.card({ title: "History", body: UI.historyTable(options.activity) })}</div></div>`;
    } catch (error) {
      if (turn === Router.turn) container.innerHTML = back + AuditList.error(error, "Rule decision");
    }
  },

  detail(row) {
    const outcome = this.outcome(row);
    const person = AuditList.person(row.actor, row.actor_name);
    return {
      status: UI.pill(outcome, "info"), owner: person,
      href: TrailPageView.recordLink(row.case_ref),
      facets: [["Version", row.version > 0 ? escapeHtml(row.version) : ""],
        ["Case", AuditList.record(row.case_ref)], ["When", UI.dateTime(row.at)]],
      items: AuditList.section("Inputs", row.input) + AuditList.section("Decision", row.output)
        + AuditList.section("Rule evidence", row.trace),
      insight: this.reason(row) ? UI.insight({ summary: this.reason(row) }) : "",
      activity: [{ title: outcome, date: row.at, detail: person }],
    };
  },
};

Router.register("audit-rule-decisions", RuleDecisionsView);
