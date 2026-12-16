/**
 * The role home boards (Operations, Buyer, Manager, Finance, Admin): one frame for every role. The server works out
 * every figure and every sentence (GET /api/workspace/board/{board}); this file only draws them. The work list is the
 * kit's one table: Document, Supplier (Item for Operations), Issue, Action. AI suggestions are rows of it (a sparkle in the
 * Issue, the action Review). No charts here (owner, 11 Dec): they are in Reports (board-charts.js). A row opens its
 * record's full page; the Autopilot line counts today's work from its own page's API.
 */
const HomeBoard = (() => {
  const esc = escapeHtml;
  const SHOWN = 8;
  // who may read the Autopilot log (autopilot_api.LOG_READ); the line is left out for anyone else
  const LOG_READERS = ["admin.settings", "admin.rules", "mrp.run", "material.manage", "request.approve", "rfq.send",
    "po.create", "po.approve", "grn.create", "budget.manage"];
  const dateLine = new Intl.DateTimeFormat("en-IN", {
    weekday: "long", day: "numeric", month: "long", year: "numeric", timeZone: "Asia/Kolkata",
  });

  const arrow = '<i class="ti ti-arrow-right" aria-hidden="true"></i>';

  function header(data) {
    const day = dateLine.format(new Date(data.as_of + "T12:00:00+05:30"));
    const names = data.places || [];
    const placeLabel = names.length > 1 ? plural(names.length, "location") : names[0];
    const places = placeLabel ? ` · ${placeLabel}` : "";
    const action = data.action ? `<a class="btn btn-primary" href="${esc(data.action.href)}">${esc(data.action.label)}${arrow}</a>` : "";
    const title = data.headline ? `<h1>${esc(UI.displayText(data.headline))}</h1>` : "";
    return `<header class="hb-head"><div><div class="hb-date">${esc(day + places)}</div>
      ${title}</div>${action}</header>`;
  }

  /** The four tiles; a line on the left edge only where a tile is red or amber (the kit draws it from the tone). */
  function figures(kpis) {
    return UI.kpiRow(kpis.map((k) => ({ label: k.label, value: k.value, sub: k.sub, href: k.href,
      tone: k.tone === "red" || k.tone === "amber" ? k.tone : "" })), "Key figures");
  }

  function chip(text, tone) {
    const kind = tone === "red" ? "blocked" : tone === "amber" ? "waiting" : "muted";
    return text ? UI.pill(text, kind, { dot: false }) : "";
  }

  /** The row's one button: the soft Action button, its verb from the standard list, spoken with the record it opens. */
  function step(item, record) {
    const verb = UI.stepVerb(item.action);
    return UI.nextStep(verb, { href: item.href || "#", aria: `${verb} ${record}` });
  }

  const HAS_SUPPLIER = /^(?:PO|PI|PAY|PYR|RFQ|GRN|INV|SUP|ADV|DN|CN)-/i;

  /** The second column. Operations: the item (the title without its "Late:" or "Stock check:" lead-in). The others: the
   * supplier, for a document that has one: the start of the detail (a purchase order), the words before the colon of a title
   * such as "Pune Copper Co.: Price above the order" (an invoice), or the name in "Payment to Deccan Castings failed". A
   * request or a stock check has no supplier yet: a dash. The whole of what the server said is on hover. */
  function second(item, board) {
    const title = String(item.title || "");
    const lead = /^([^:]{2,60}):\s+(.+)$/.exec(title);
    if (board === "operations") return lead ? lead[2] : title;
    // the Manager's board names the item: the first part of the server's detail ("Pump shaft", "10 lines, 4 short")
    if (board === "manager") return String(item.detail || "").split(" · ")[0];
    if (item.supplier) return item.supplier;
    if (!HAS_SUPPLIER.test(item.record || "")) return "";
    const paid = /^Payment to (.+?) (?:failed|was returned|returned)/i.exec(title);
    if (paid) return paid[1];
    if (lead && /^(?:PI|INV)-/i.test(item.record)) return lead[1];
    return String(item.detail || "").split(" · ")[0];
  }

  function hover(item) {
    const money = item.amount != null ? UI.money(item.amount, true) : "";
    const day = item.due ? `due ${UI.listDate(item.due)}` : item.when ? `${item.note ? item.note + " " : ""}${item.when}` : item.note || "";
    return [UI.displayText(item.title), UI.displayText(item.detail), money, UI.displayText(day)].filter(Boolean).join(" · ");
  }

  /** One case of "Needs you now" as a row of the one work-list table. */
  function workRow(item, board, index) {
    const record = item.record || item.title || "";
    const tip = hover(item);
    return { key: String(index), href: item.href || "", cells: {
      doc: UI.tableText(record, "doc-no", `${record}${item.title && item.record ? " · " + item.title : ""}`),
      who: UI.tableText(second(item, board) || "—", "", tip),
      issue: `<span title="${esc(tip)}">${chip(item.reason, item.tone) || '<span class="cell-muted">—</span>'}</span>`,
      actions: item.href ? step(item, record) : "",
    } };
  }

  /** An AI suggestion as a row: the sparkle in the Issue, the one action Review (combining asks first, in a dialog). */
  function suggestionRow(r, index, board) {
    const combine = r.kind === "combine";
    const record = combine ? r.links.map((link) => link.no).join(", ") : "";
    const tip = [r.area, UI.displayText(r.figure), r.why && UI.displayText(r.why)].filter(Boolean).join(" · ");
    const verb = "Review";
    const aria = `${verb} ${r.area}`;
    const action = combine && r.how ? UI.nextStep(verb, { data: { combine: index }, aria })
      : UI.nextStep(verb, { href: r.href || "#", aria });
    return { key: `rec${index}`, href: combine && r.how ? "" : r.href || "", cells: {
      doc: UI.tableText(record || "—", "doc-no", record || tip),
      who: UI.tableText(UI.displayText(r.figure), "", tip),
      issue: `<span class="hb-issue-ai" title="${esc(tip)}">${UI.autopilotStar()}${esc(r.area)}</span>`,
      actions: action,
    } };
  }

  /** The second column: Item for Operations, the Manager and Admin (owner, 11 Dec), Supplier for the Buyer and Finance. */
  function secondLabel(board) {
    return ["operations", "manager", "admin"].includes(board) ? "Item" : "Supplier";
  }

  /** A column's width in pixels for its longest text (at least the kit's width, at most `most`). */
  function fit(texts, least, most, pad) {
    const longest = Math.max(0, ...texts.map((text) => String(text || "").length));
    return Math.min(most, Math.max(least, Math.ceil(longest * 6.5) + pad));
  }

  /** The Document column grows for a name made of facts ("Bank line · 12 Dec · ₹4,380"), the Issue column for its longest chip. */
  function columns(board, work = []) {
    const names = work.map((item) => item.record).filter((name) => name && name.length < 42);
    return [{ key: "doc", label: "Document", type: "doc", width: fit(names, UI.COLUMN_WIDTHS?.doc ?? 184, 280, 20), sort: false },
      { key: "who", label: secondLabel(board), sort: false },
      { key: "issue", label: "Issue", type: "status", width: fit(work.map((item) => item.reason), 168, 260, 34), sort: false },
      UI.nextStepColumn()];
  }

  /** "Needs you now": the work, worst first, with the AI suggestions closing the first eight rows, in one table; the rest behind "Show all". */
  function queue(rows, data = {}, suggestions = []) {
    const board = data.board;
    const total = rows.length + suggestions.length;
    const shown = data.queue_limit || SHOWN;
    // the suggestions close the first eight rows, as in the mock, so they are seen without "Show all"; the rest follow the work
    const work = rows.map((item, i) => workRow(item, board, i));
    const ideas = suggestions.map((r, i) => suggestionRow(r, i, board));
    const lead = Math.min(ideas.length, Math.floor(shown / 2));
    const all = total > shown ? [...work.slice(0, shown - lead), ...ideas.slice(0, lead), ...work.slice(shown - lead), ...ideas.slice(lead)]
      : [...work, ...ideas];
    const more = total > shown;
    const list = total ? UI.dataTable({ label: "Needs you now", worklist: true, open: true, columns: columns(board, rows), rows: all })
      : `<div class="hb-empty">Nothing needs you now.</div>`;
    const foot = more ? `<div class="table-foot"><span>${shown} of ${total}, worst first</span>${data.queue_href
      ? `<a class="foot-link" href="${esc(data.queue_href)}">Show all ${total}</a>`
      : `<button type="button" class="btn btn-sm" data-hb-all aria-expanded="false">Show all ${total}</button>`}</div>` : "";
    return `<section class="card hb-card" aria-labelledby="hbQueueTitle" data-shown="${shown}" data-hrefs="${esc(JSON.stringify(all.map((r) => r.href)))}">
      <div class="hb-card-head"><div class="hb-title-row"><h2 id="hbQueueTitle">Needs you now</h2><span class="hb-count">${total}</span></div></div>${list}${foot}</section>`;
  }

  /**
   * "Coming up": what will come to this person in the next 7 working days, as the server says (`coming_up`: date, what, href);
   * nothing is added here. One table of date and what; a row opens its record.
   */
  function coming(rows = []) {
    const list = rows.length ? UI.dataTable({ label: "Coming up", worklist: true, open: true,
      columns: [{ key: "date", label: "Date", type: "date", sort: false }, { key: "what", label: "What", sort: false }],
      rows: rows.map((row, i) => ({ key: `up${i}`, href: row.href || "", cells: { date: String(row.date || "").slice(0, 10),
        what: UI.tableText(row.what, "", `${row.what}${row.record ? " · " + row.record : ""}`) } })) })
      : `<div class="hb-empty">Nothing is coming up.</div>`;
    return `<section class="card hb-card hb-coming" aria-labelledby="hbComingTitle" data-hrefs="${esc(JSON.stringify(rows.map((row) => row.href || "")))}">
      <div class="hb-card-head"><div class="hb-title-row"><h2 id="hbComingTitle">Coming up</h2><span class="hb-sub">next 7 working days</span></div></div>${list}</section>`;
  }

  /** Rows past the first eight stay hidden until "Show all". */
  function fold(card) {
    const shown = Number(card.dataset.shown);
    const rows = [...card.querySelectorAll("tbody tr")];
    rows.forEach((row, i) => { row.hidden = i >= shown; });
  }

  /** The buyer confirms in one dialog that lists the lines; the server makes one RFQ or one order, or refuses. */
  async function combine(card, button) {
    const rfq = card.how === "rfq";
    const label = rfq ? "Create one RFQ" : "Create one PO";
    const sure = await UI.confirmAction({
      title: `${label} for ${plural(card.links.length, "requisition")}?`,
      message: rfq
        ? "These lines are quoted together in one draft quotation request. Nothing goes to a supplier until a buyer confirms it."
        : "These lines are ordered together: one order for each supplier, approved by the usual rule.",
      links: card.lines.map((line) => ({ href: `#/requisitions/${line.request_no}`,
        label: `${line.request_no} line ${line.line_no}`, detail: `${line.name} · ${UI.displayText(`${line.qty} ${line.uom || ""}`.trim())}` })),
      confirmLabel: label,
    });
    if (!sure || !button.isConnected) return false;
    button.disabled = true;
    const res = await API.postJSON("/api/buying/combine", { how: card.how,
      lines: card.lines.map(({ request_no, line_no }) => ({ request_no, line_no })) });
    if (!res.ok) {
      const detail = res.data?.detail;
      UI.toast(typeof detail === "string" ? detail : "These lines could not be combined.", "error");
      button.disabled = false;
      return true; // the board may have changed under the buyer: draw it again
    }
    const [number] = res.data.rfqs || res.data.pos || [];
    UI.actionToast({ number, outcome: rfq ? "made, waiting for you to confirm sending" : "made",
      href: number ? `#/${rfq ? "rfqs" : "purchase-orders"}/${number}` : undefined });
    return true;
  }

  async function autopilot(outlet) {
    let data;
    if (!Auth.can(...LOG_READERS)) {
      outlet.remove();
      return;
    }
    try {
      data = await API.getJSON("/api/autopilot/activity?period=recent");
    } catch {
      outlet.remove();
      return;
    }
    if (!outlet.isConnected) return;
    const done = data.done || [];
    const groups = [...Map.groupBy(done, (item) => item.what || item.action)].map(([what, items]) => `${what}: ${items.length}`);
    const what = groups.length ? groups.join(" · ") : "No completed actions in the last 30 days";
    outlet.outerHTML = `<a class="card hb-auto" href="#/automated-report?period=recent&amp;view=done"><span class="hb-tile is-auto" aria-hidden="true"><i class="ti ti-bolt"></i></span>
      <span><strong>${esc(plural(data.summary?.done ?? done.length, "automated action"))} in the last 30 days</strong>
      <span class="hb-auto-what">${esc(what)}</span></span><span class="hb-auto-more">see each with its reason${arrow}</span></a>`;
  }

  /** A click on a row (not on its button) opens the record. */
  function open(event) {
    const row = event.target.closest("tr[data-row-key]");
    if (!row || event.target.closest("a, button")) return;
    const card = row.closest("[data-hrefs]");
    const href = JSON.parse(card.dataset.hrefs)[[...card.querySelectorAll("tbody tr")].indexOf(row)];
    if (href) window.location.hash = UI.recordPage(href) || href;
  }

  /** Draws the board; false when the server has no boards yet (an older backend), so the caller keeps its own page. */
  async function render(container, board) {
    UI.loadStyles("css/home-board.css");
    const host = document.createElement("div");
    host.className = "hb role-dashboard";
    host.dataset.board = board;
    container.replaceChildren(host);
    host.innerHTML = UI.loadingState(5, "Loading your dashboard…");
    let data;
    try {
      data = await API.getJSON(`/api/workspace/board/${encodeURIComponent(board)}`);
    } catch (error) {
      if (error?.status === 404) return false;
      host.innerHTML = error?.status === 403 ? UI.noAccess({ what: "this dashboard", error }) : UI.errorState({});
      return true;
    }
    if (!host.isConnected) return true;
    host.innerHTML = header(data) + figures(data.kpis) +
      `<div class="hb-grid"><div class="hb-main">${queue(data.queue, data, data.recommendations)}
        ${data.activity === false ? "" : "<div data-hb-autopilot></div>"}</div>${coming(data.coming_up)}</div>`;
    const card = host.querySelector("[data-shown]");
    if (card) fold(card);
    host.addEventListener("click", open);
    host.addEventListener("click", async (event) => {
      const all = event.target.closest("[data-hb-all]");
      if (all) {
        const expanded = all.getAttribute("aria-expanded") === "true";
        all.setAttribute("aria-expanded", String(!expanded));
        const rows = [...all.closest("section").querySelectorAll("tbody tr")];
        rows.forEach((row, i) => { row.hidden = expanded && i >= Number(all.closest("section").dataset.shown); });
        all.textContent = expanded ? `Show all ${rows.length}` : "Show fewer";
        return;
      }
      const button = event.target.closest("[data-combine]");
      if (button && await combine(data.recommendations[Number(button.dataset.combine)], button)) await render(container, board);
    });
    const activity = host.querySelector("[data-hb-autopilot]");
    if (activity) void autopilot(activity);
    return true;
  }

  return { render, queue, fold, second, coming, secondLabel, columns };
})();
