/* Accounts payable, Finance and Administration dashboard cards. */
(function () {
  const DASH_PREVIEW = 4;
  const TITLES = { ap: "Accounts Payable Dashboard", finance: "Finance Dashboard", admin: "Administration Dashboard" };
  const esc = escapeHtml;
  const byDate = (a, b) => (a || "9999-99-99").localeCompare(b || "9999-99-99");
  const words = (value) => String(value || "").replaceAll("_", " ").replace(/^./, (c) => c.toUpperCase());
  const calendarDate = new Intl.DateTimeFormat("en-IN", {
    timeZone: "Asia/Kolkata", day: "numeric", month: "short", year: "numeric",
  });
  const dateText = (date) => date ? calendarDate.format(new Date(date.slice(0, 10))) : "";
  const describe = (...parts) => parts.filter(Boolean).join(" · ");
  const asOf = (date) => `As of ${dateText(date)}`;
  const payDate = (date, today) => date
    ? describe(dateText(date), date < today ? "Overdue" : date === today ? "Due today" : "")
    : "No due date";

  const ist = new Intl.DateTimeFormat("en-IN", {
    timeZone: "Asia/Kolkata", day: "numeric", month: "short", hour: "2-digit", minute: "2-digit", hourCycle: "h23",
  });
  const istTime = (value) => value ? `${ist.format(new Date(value))} IST` : "";

  // Use paise for grouping and ranking. The API supplies the net payable for each item.
  function paise(value) {
    const [rupees, fraction = ""] = String(value).split(".");
    const amount = BigInt(rupees.replace("-", "")) * 100n + BigInt(fraction.padEnd(2, "0"));
    return rupees.startsWith("-") ? -amount : amount;
  }

  const inr = new Intl.NumberFormat("en-IN");
  function money(p) {
    const absolute = p < 0n ? -p : p;
    return `${p < 0n ? "−" : ""}₹${inr.format(absolute / 100n)}.${String(absolute % 100n).padStart(2, "0")}`;
  }

  function dashboard(host, ctx, role, purpose, build) {
    const reads = new Map();
    const get = (path) => {
      if (!reads.has(path)) reads.set(path, Promise.resolve().then(() => ctx.api.getJSON(path)));
      return reads.get(path);
    };
    const permissions = ctx.me?.permissions || [];
    const can = (permission) => permissions.includes(permission);
    const links = [];
    const attrs = (route, params) => {
      const index = links.push([route, params]) - 1;
      const { id, ...filters } = params;
      const search = new URLSearchParams(Object.entries(filters).filter(([, value]) => value != null));
      const href = `#/${route}${id == null ? "" : `/${encodeURIComponent(id)}`}${search.size ? `?${search}` : ""}`;
      return `href="${esc(href)}" data-money-link="${index}"`;
    };
    const link = (label, route, params, cls = "") =>
      `<a ${attrs(route, params)} class="${cls}">${esc(label)}</a>`;
    const empty = (title) => UI.emptyState({ title, compact: true });
    const unavailable = (reason) => UI.emptyState({ title: "Not available yet", text: esc(reason), compact: true });

    function queue(rows, { route, params, noun, none, capped = false, note = "", summary = "" }) {
      const list = rows.length ? rows.slice(0, DASH_PREVIEW).map((row) =>
        `<a class="todo-row" ${attrs(route, { ...params, ...row.params })}>
          <span style="min-width:0;overflow-wrap:anywhere"><strong>${esc(row.title)}</strong>
            ${row.lines.map((line) => `<span class="sub" style="display:block">${esc(line)}</span>`).join("")}
          </span>
          <i class="ti ti-chevron-right" aria-hidden="true"></i>
        </a>`).join("") : empty(none);
      const label = summary || (capped ? `${rows.length} returned` : plural(rows.length, noun));
      const total = link(label, route, params, "btn btn-sm");
      return `<div class="u-stack-sm"><div class="btn-row">${total}${note ? `<span class="cell-muted">${esc(note)}</span>` : ""}</div>${list}</div>`;
    }

    const { cards, charts = [] } = build({ get, can, link, queue, empty, unavailable });
    host.innerHTML = `<div class="u-stack money-dashboard">
      <div class="page-header">
        <h1>${TITLES[role]}</h1>
        <p>${esc(describe(ctx.me?.tenant_name, purpose))}</p>
      </div>
      <div class="two-col">${cards.map(() => '<div data-money-card style="min-width:0"></div>').join("")}</div>
      ${charts.map(() => '<div data-money-card style="min-width:0"></div>').join("")}
    </div>`;
    const root = host.firstElementChild;
    root.addEventListener("click", (event) => {
      const anchor = event.target.closest("[data-money-link]");
      if (!anchor) return;
      event.preventDefault();
      ctx.openRoute(...links[Number(anchor.dataset.moneyLink)]);
    });

    const slots = [...root.querySelectorAll("[data-money-card]")];
    return Promise.all([...cards, ...charts].map(async ({ title, sub, load }, index) => {
      const slot = slots[index];
      const card = (body) => UI.card({ title: esc(title), sub: esc(sub), body });
      slot.innerHTML = card(UI.loadingState(2, `Loading ${title.toLowerCase()}`));
      try {
        slot.innerHTML = card(await load());
      } catch (error) {
        slot.innerHTML = card(error?.status === 403
          ? UI.emptyState({ title: "Access restricted", text: esc(error.detail || "This list requires permission."), compact: true })
          : UI.errorState({ title: "This list could not load", text: "Reload the dashboard to try again." }));
      }
    }));
  }

  // Detail reads are necessary for per-line reasons and payment-run steps.
  async function details(rows, read) {
    const out = [];
    for (let i = 0; i < rows.length; i += 6) {
      out.push(...await Promise.all(rows.slice(i, i + 6).map(read)));
    }
    return out;
  }

  const INVOICE_REASONS = {
    duplicate: "Duplicate invoice",
    match: "Match discrepancy",
    tax: "Tax discrepancy",
    price_variance: "Price variance",
    qty_over_received: "Quantity exceeds receipts",
    service_not_confirmed: "Service confirmation missing",
    irn_missing: "Invoice reference number missing",
    gstin_mismatch: "GSTIN mismatch",
    tax_not_allowed: "GST charged by an ineligible supplier",
    tax_head: "Incorrect tax split",
    gst_mismatch: "GST mismatch",
    arithmetic_mismatch: "Invoice arithmetic discrepancy",
  };
  const GST_OUTCOMES = {
    differs: "Values differ", gstin_differs: "GSTIN differs", only_2b: "Only in GSTR-2B",
    only_books: "Only in books", duplicate: "Duplicate",
  };

  function ap(host, ctx) {
    const today = businessToday();
    return dashboard(host, ctx, "ap", "Check invoice capture, matching and reconciliation", ({ get, can, queue, link, empty }) => {
      const blocked = () => get("/api/invoices?status=blocked");
      const invoices = (tab, noun, none) => ({ route: "invoices", params: { tab }, noun, none });
      const held = { tab: "blocked", status: "blocked", sort: "due_date" };
      return {
        cards: [
          { title: "Blocked Invoices", sub: "Earliest due first", load: async () => {
            const rows = await blocked();
            const cases = await get("/api/exceptions?kind=invoice").catch(() => null);
            const byInvoice = new Map((cases?.rows || []).map((row) => [row.ref, row]));
            return queue([...rows].sort((a, b) => byDate(a.due_date, b.due_date)).map((row) => {
              const duplicate = row.block === "duplicate" || row.duplicate_of;
              const work = byInvoice.get(row.id);
              return {
                title: describe(row.id, row.supplier),
                lines: [
                  describe(duplicate ? "Duplicate invoice" : "Blocked", row.number, payDate(row.due_date, today)),
                  row.reason || work?.reason,
                  describe(work?.owner, work?.next_step || row.next_action || "Review invoice evidence"),
                ].filter(Boolean),
                params: { id: row.id },
              };
            }), { ...invoices("blocked", "invoice", "No blocked invoices"), params: held, capped: rows.length >= 500 });
          } },
          { title: "AI-Captured Drafts", sub: "Oldest supplier documents awaiting review", load: async () => {
            const rows = await get("/api/invoice-drafts");
            return queue([...rows].sort((a, b) => byDate(a.received_on || a.created_at, b.received_on || b.created_at)).map((row) => ({
              title: describe(row.supplier || "Unknown supplier", row.number || row.filename),
              lines: [
                describe(dateText(row.received_on || row.created_at), words(row.source),
                  row.path === "model" ? "AI extraction" : row.path === "qr" ? "QR extraction" : "Needs manual entry"),
                row.problems?.[0] || (row.path === "model" && row.confidence != null
                  ? `Extraction confidence ${Number(row.confidence).toLocaleString("en-IN", { style: "percent", maximumFractionDigits: 1 })}`
                  : "Review supplier document"),
              ],
              params: { draftId: row.id },
            })), { ...invoices("drafts", "draft", "No drafts awaiting review"), capped: rows.length >= 200 });
          } },
          { title: "Invoice Matching", sub: "Booked invoices awaiting matching", load: async () => {
            const rows = await get("/api/invoices?status=received");
            return queue(rows.filter((row) => row.type === "invoice").sort((a, b) => byDate(a.due_date, b.due_date)).map((row) => ({
              title: describe(row.id, row.supplier),
              lines: [describe(row.number, payDate(row.due_date, today)), `${formatMoney(row.total)} including GST · Review the match`],
              params: { id: row.id },
            })), { ...invoices("to_check", "invoice", "No invoices awaiting matching"),
              params: { tab: "to_check", status: "received", type: "invoice", sort: "due_date" }, capped: rows.length >= 500 });
          } },
          { title: "Uninvoiced Receipts", sub: "Goods received but not invoiced, oldest balance first", load: async () => {
            const data = await get("/api/reconciliation/received-not-invoiced");
            return queue(data.lines.filter((row) => paise(row.not_invoiced) > 0n).sort((a, b) => byDate(a.since, b.since)).map((row) => ({
              title: describe(row.supplier, `${row.po_no} line ${row.line_no}`),
              lines: [describe(row.description, dateText(row.since)),
                describe(`${formatQty(row.received_qty)} received`, `${formatQty(row.invoiced_qty)} invoiced`),
                `${formatMoney(row.not_invoiced)} uninvoiced before GST`],
              params: { supplier: row.supplier_code, po: row.po_no, line: row.line_no },
            })), { route: can("invoice.view") ? "reconciliation/grni" : "reconciliation",
              params: { tab: "grni", as_of: data.as_of, balance: "not_invoiced", sort: "since" },
              noun: "order line", none: "No receipts awaiting invoices", note: asOf(data.as_of) });
          } },
          { title: "GSTR-2B Exceptions", sub: "Differences in current GST comparisons", load: async () => {
            const imports = await get("/api/gst/gstr2b");
            if (!imports.length) return empty("No GSTR-2B comparisons yet");
            const rows = imports.flatMap((row) => Object.entries(GST_OUTCOMES).filter(([reason]) => row.outcomes[reason] > 0)
              .map(([reason, label]) => ({
                title: describe(label, row.period),
                lines: [describe(row.gstin, plural(row.outcomes[reason], "document"))],
                params: { importId: row.id, period: row.period, gstin: row.gstin, outcome: reason },
              })));
            return queue(rows, { route: can("gst.reconcile") ? "reconciliation/gstr2b" : "close",
              params: { tab: "gst", filter: "differences" },
              noun: "exception group", none: "No differences in current comparisons" });
          } },
        ],
        charts: [
          { title: "Invoice Blocks by Reason", sub: `Distinct blocked invoices per reason · ${asOf(today)}`, load: async () => {
            const rows = await blocked();
            const groups = new Map();
            const current = await details(rows, async (row) => {
              if (row.block === "duplicate") return { ...row, match: [] };
              return get(`/api/invoices/${encodeURIComponent(row.id)}`);
            });
            for (const row of current) {
              if (row.status !== "blocked") continue;
              const active = row.match.filter((match) => match.result === "blocked" && !match.resolution);
              const reasons = new Set(active.flatMap((match) => match.reasons));
              if (!reasons.size) reasons.add(row.block || "other");
              for (const reason of reasons) {
                if (!groups.has(reason)) groups.set(reason, { all: new Set(), due: new Set() });
                const group = groups.get(reason);
                group.all.add(row.id);
                if (row.due_date && row.due_date <= today) group.due.add(row.id);
              }
            }
            const ranked = [...groups].sort((a, b) => b[1].all.size - a[1].all.size);
            if (!ranked.length) return empty("No current invoice blocks");
            const max = ranked[0][1].all.size;
            return `<div class="table-wrap"><table class="data-table">
              <thead><tr><th>Reason</th><th class="num">Blocked invoices</th><th class="num">Due or overdue</th></tr></thead>
              <tbody>${ranked.map(([reason, group]) => {
                const params = { ...held, reason };
                const label = INVOICE_REASONS[reason] || words(reason);
                return `<tr><th scope="row">${link(label, "invoices", params)}
                    <div class="progress-bar" aria-hidden="true">
                      <span style="width:${100 * group.due.size / max}%;background:var(--color-warning)"></span>
                      <span style="width:${100 * (group.all.size - group.due.size) / max}%;background:var(--color-primary)"></span>
                    </div></th>
                  <td class="num">${link(group.all.size, "invoices", params)}</td>
                  <td class="num">${link(group.due.size, "invoices", { ...params, due_through: today })}</td></tr>`;
              }).join("")}</tbody>
              </table></div>${rows.length >= 500 ? '<p class="cell-muted">Counts cover the first 500 blocked records returned.</p>' : ""}`;
          } },
        ],
      };
    });
  }

  const CASH_GROUPS = ["MSME invoices", "Other invoices", "Advances"];
  const CASH_KEYS = ["msme", "other", "advance"];
  const CASH_COLOURS = ["primary", "info", "warning"];
  const cashGroup = (row) => row.kind === "advance" ? 2 : row.msme ? 0 : 1;

  function cashColumns(dates, segment, percent, openDay) {
    return `<div class="money-cash-chart">
      ${dates.map(([day, parts]) => `<div class="money-cash-day">
        <div class="money-cash-bar" aria-hidden="true">${parts.map((amount, i) => `<span style="height:${percent(amount)}%;${segment(i)}"></span>`).join("")}</div>
        ${openDay(day ? dateText(day).replace(/\s+\d{4}$/, "") : "Undated", day)}
      </div>`).join("")}
    </div>`;
  }

  function cashByDate(due, today, route, params, link, empty) {
    if (!due.length) return empty("No eligible payments to schedule");
    if (!document.getElementById("money-cash-styles")) {
      const style = document.createElement("style");
      style.id = "money-cash-styles";
      style.textContent = `
        .money-cash-chart { display:flex; gap:var(--space-3); overflow:auto; padding-bottom:var(--space-3); }
        .money-cash-day { display:grid; justify-items:center; flex:0 0 auto; min-width:6rem; font-size:var(--text-sm); }
        .money-cash-bar { display:flex; flex-direction:column-reverse; height:7rem; width:2rem; border-bottom:1px solid var(--color-border-strong); }
        .money-cash-bar span { flex-shrink:0; }
      `;
      document.head.append(style);
    }
    const byDay = new Map();
    for (const row of due) {
      if (!byDay.has(row.pay_by)) byDay.set(row.pay_by, [0n, 0n, 0n]);
      byDay.get(row.pay_by)[cashGroup(row)] += paise(row.net);
    }
    const dates = [...byDay].sort((a, b) => byDate(a[0], b[0]));
    const totals = dates.map(([, parts]) => parts.reduce((sum, amount) => sum + amount, 0n));
    const max = totals.reduce((largest, amount) => amount > largest ? amount : largest, 0n);
    const segment = (i) => `background:var(--color-${CASH_COLOURS[i]})`;
    const percent = (amount) => max > 0n ? Number(amount * 10000n / max) / 100 : 0;
    const dayParams = (day) => ({ ...params, pay_by: day || "undated" });
    return `${cashColumns(dates, segment, percent, (label, day) => link(label, route, dayParams(day)))}
      <div class="table-wrap"><table class="data-table">
      <thead><tr><th>Payment date</th>${CASH_GROUPS.map((name, i) =>
        `<th class="num"><i aria-hidden="true" style="display:inline-block;width:.6em;height:.6em;${segment(i)}"></i> ${name}</th>`).join("")}<th class="num">Net payable</th></tr></thead>
      <tbody>${dates.map(([day, parts], i) => {
        const dateParams = dayParams(day);
        return `<tr><th scope="row">${link(payDate(day, today), route, dateParams)}</th>
          ${parts.map((amount, j) =>
            `<td class="num">${link(money(amount), route, { ...dateParams, segment: CASH_KEYS[j] })}</td>`).join("")}
          <td class="num">${link(money(totals[i]), route, dateParams)}</td></tr>`;
      }).join("")}</tbody></table></div>`;
  }

  function runStep(run, can) {
    if (run.status === "proposed") {
      const next = run.steps.find((step) => !step.approved_at);
      return describe(next?.name, run.can_approve ? "Review for approval" : "Waiting for approval");
    }
    if (run.status === "approved") return can("payment.propose") && run.can_file
      ? "Finance · Prepare the bank file" : "Finance · Waiting for the bank file";
    if (run.payments.some((payment) => payment.status === "in_file")) {
      return "Finance · Bank file made, recording pending";
    }
    return "Bank file made · Review settlement";
  }

  function budgetRows(rows, dimension, queue, period) {
    const ranked = rows.map((row) => ({ row, left: paise(row.left) }))
      .sort((a, b) => a.left < b.left ? -1 : a.left > b.left ? 1 : 0);
    return queue(ranked.map(({ row, left }) => ({
      title: describe(row.cost_centre_name || row[dimension], row.gl_code),
      lines: [
        describe(`${formatMoney(row.spent)} actual`, `${formatMoney(row.committed)} committed`),
        describe(`${formatMoney(row.budget)} budget`, row.over ? `${money(-left)} over` : `${formatMoney(row.left)} left`),
      ],
      params: { [dimension]: row[dimension], gl_code: row.gl_code },
    })), { route: "control-tower", params: { tab: "budgets", dimension, sort: "headroom" },
      noun: "budget line", none: "No budgets in this reporting period", note: period });
  }

  function finance(host, ctx) {
    const today = businessToday();
    const due = { tab: "due", on: today, sort: "pay_by" };
    return dashboard(host, ctx, "finance", "Schedule payments, review commitments and reconcile settlement", ({ get, can, queue, link, empty, unavailable }) => {
      const payable = () => get(`/api/payment-runs/due?on=${encodeURIComponent(today)}`);
      const dueRoute = can("payment.propose") ? "payments/due" : "payments";
      return {
        cards: [
          { title: "Payments Due", sub: asOf(today), load: async () => {
            const data = await payable();
            const rows = [...data.due].sort((a, b) => byDate(a.pay_by, b.pay_by)).map((row) => ({
              title: describe(row.invoice || row.po_no, row.supplier),
              lines: [
                describe(CASH_GROUPS[cashGroup(row)].replace(/s$/, ""), payDate(row.pay_by, today),
                  row.msme_deadline && `MSME deadline ${dateText(row.msme_deadline)}`),
                `${formatMoney(row.net)} net payable`,
              ],
              params: { pay_by: row.pay_by, invoice: row.invoice, po: row.po_no, segment: CASH_KEYS[cashGroup(row)] },
            }));
            const held = data.held.length
              ? link(`${plural(data.held.length, "item")} on hold`, dueRoute, { ...due, filter: "held" }, "btn btn-sm")
              : "";
            return queue(rows, { route: dueRoute, params: due, noun: "eligible item", none: "Nothing is eligible for payment" }) + held;
          } },
          { title: "Payment Runs", sub: "Open runs, oldest payment date first", load: async () => {
            const runs = await get("/api/payment-runs");
            const open = runs.filter((run) => ["proposed", "approved", "file_generated"].includes(run.status))
              .sort((a, b) => byDate(a.run_date, b.run_date));
            const shown = await details(open.slice(0, DASH_PREVIEW), (row) => get(`/api/payment-runs/${encodeURIComponent(row.id)}`));
            const byId = new Map(shown.map((run) => [run.id, run]));
            return queue(open.map((row) => ({
              title: row.id,
              lines: [describe(dateText(row.run_date), `${formatMoney(row.total)} net payable`),
                byId.has(row.id) ? runStep(byId.get(row.id), can) : words(row.status)],
              params: { id: row.id },
            })), { route: "payments/runs", params: { tab: "runs", filter: "open", sort: "run_date" },
              noun: "open run", none: "No open payment runs" });
          } },
          { title: "Supplier Bank Verification", sub: "Bank details awaiting verification", load: async () => can("supplier.verify_bank")
            ? unavailable("A combined queue for portal and staff bank submissions is pending.")
              + link("Open supplier bank records", "payments/bank-verification", {}, "btn btn-sm")
            : empty("Bank verification requires permission") },
          { title: "Budget Utilisation", sub: "Actuals, commitments and headroom", load: async () => {
            const data = await get("/api/budgets/variance");
            if (!data.rows.length && !data.locations.length) return empty("No budgets in this reporting period");
            const period = `${data.from} to ${data.to}`;
            return UI.tabs("moneyBudget", [
              { key: "cost_centre", label: "Cost centres", html: data.rows.length ? budgetRows(data.rows, "cost_centre", queue, period) : "" },
              { key: "location", label: "Locations", html: data.locations.length ? budgetRows(data.locations, "location", queue, period) : "" },
            ]);
          } },
          { title: "Period Close Status", sub: "Financial periods through the current month", load: async () => {
            const data = await get("/api/close/periods");
            const rows = data.periods.filter((row) => row.period <= today.slice(0, 7)).sort((a, b) => {
              const rank = { open: 0, locked: 1, future: 2, closed: 3 };
              return rank[a.status] - rank[b.status] || byDate(a.period, b.period);
            });
            return queue(rows.map((row) => ({
              title: row.label,
              lines: [describe(row.status === "future" ? "Current month in progress" : words(row.status), row.reason)],
              params: { period: row.period },
            })), { route: "budgets-period-close/period-close", params: { tab: "month", fy: data.fy },
              noun: "period", none: "No financial periods", note: `FY ${data.fy}` });
          } },
          { title: "Unreconciled Bank Transactions", sub: "Open bank statement lines, oldest dated first", load: async () => {
            const rows = await get("/api/reconciliation/bank-lines");
            return queue(rows.map((row) => ({
              title: row.utr || `Bank line ${row.id}`,
              lines: [describe(dateText(row.value_date), formatMoney(row.amount), words(row.direction)), row.why || "Review the bank line"],
              params: { lineId: row.id },
            })), { route: "reconciliation/bank", params: { tab: "bank", status: "open" },
              noun: "bank line", none: "No unreconciled bank transactions" });
          } },
        ],
        charts: [
          { title: "Cash due by payment date", sub: `Eligible net INR · ${asOf(today)}`, load: async () =>
            cashByDate((await payable()).due, today, dueRoute, due, link, empty) },
        ],
      };
    });
  }

  function feedIssues(feeds, runs) {
    return feeds.flatMap((feed) => {
      const recent = runs.find((run) => run.finished_at && run.entities?.[feed.entity]
        && (!feed.connection_id || run.connection_id === feed.connection_id));
      const report = recent?.entities[feed.entity];
      const failed = ["failed", "partial"].includes(report?.status);
      if (!failed && feed.last_synced_at && !feed.stale) return [];
      const status = failed ? "Update failed" : feed.last_synced_at ? "Update overdue" : "No data received";
      return [{
        title: describe(feed.label, status),
        lines: [
          feed.last_synced_at ? `Data last updated ${istTime(feed.last_synced_at)}` : "Data last updated — no successful update",
          describe(`${feed.threshold_hours} h update threshold`, failed ? report.reason : ""),
        ],
        params: { entity: feed.entity, connection_id: feed.connection_id ?? recent?.connection_id },
        rank: failed ? 0 : feed.stale ? 1 : 2,
        time: feed.last_synced_at,
      }];
    }).sort((a, b) => a.rank - b.rank || byDate(a.time, b.time));
  }

  function admin(host, ctx) {
    return dashboard(host, ctx, "admin", "Review integration health, job failures and company readiness", ({ get, queue, empty }) => ({
      cards: [
        { title: "Feed Status", sub: "Data feeds needing attention", load: async () => {
          const [feeds, runs, connections] = await Promise.all([
            get("/api/erp/freshness"), get("/api/erp/runs").catch(() => null), get("/api/erp/connections").catch(() => null),
          ]);
          if (connections?.length === 0) return empty("No ERP connections configured");
          return queue(feedIssues(feeds, runs || []), {
            route: "integrations/erp", params: { tab: "integrations", section: "freshness", filter: "attention" },
            noun: "feed", none: runs ? "No data feeds need attention" : "No overdue or missing feeds reported",
            note: runs ? "" : "Latest feed results unavailable",
          });
        } },
        { title: "Latest sync result", sub: "Most recent integration run", load: async () => {
          const runs = await get("/api/erp/runs");
          if (!runs.length) return empty("No sync runs yet");
          const [run] = runs;
          return queue([{
            title: describe(run.display_system, `Run ${run.id}`),
            lines: [
              describe(words(run.status), run.finished_at ? `Completed ${istTime(run.finished_at)}` : `Started ${istTime(run.started_at)}`),
              run.outcome_counts?.rejected == null ? "" : `${plural(run.outcome_counts.rejected, "row")} refused`,
              run.note,
            ].filter(Boolean),
            params: { id: run.id },
          }], { route: "integrations/erp", params: { tab: "integrations", section: "runs", sort: "latest" }, summary: "Sync history" });
        } },
        { title: "Failed Jobs", sub: "Background jobs needing review", load: async () => {
          const data = await get("/api/exceptions?kind=job_failed");
          return queue(data.rows.map((row) => ({
            title: describe(row.ref, row.owner),
            lines: [row.reason, describe(`${plural(row.age_days, "working day")} open`, row.next_step)],
            params: { taskId: row.task_id, ref: row.ref },
          })), { route: "audit-jobs/failed-jobs", params: { kind: "job_failed" }, noun: "failed job", none: "No failed jobs to review" });
        } },
        { title: "Go-Live Readiness", sub: "Checks blocking readiness", load: async () => {
          const data = await get("/api/company/readiness");
          const blockers = data.checks.filter((row) => !row.ok && row.severity === "blocker");
          return queue(blockers.map((row) => ({
            title: row.title,
            lines: [`${words(row.group)} stage`, row.problems[0] || "Review setup"].filter(Boolean),
            params: { check: row.code, group: row.group },
          })), { route: "configuration/setup", params: { tab: "readiness", filter: "blockers" },
            noun: "blocker", none: "No readiness blockers", note: words(data.state) });
        } },
      ],
    }));
  }

  RoleDashboards.register("ap", { title: TITLES.ap, render: ap });
  RoleDashboards.register("finance", { title: TITLES.finance, render: finance });
  RoleDashboards.register("admin", { title: TITLES.admin, render: admin });
})();
