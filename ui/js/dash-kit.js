/** Shared dashboard markup. Put the components inside .dash-kit and route their hash links from the view. */
const DashKit = (() => {
  const esc = escapeHtml;
  const tones = ["danger", "warning", "success", "info", "neutral"];
  const icons = {
    arrow: '<path d="M4 12h15m-6-6 6 6-6 6"/>',
    chevron: '<path d="m6 9 6 6 6-6"/>',
    info: '<circle cx="12" cy="12" r="9"/><path d="M12 11v5m0-8h.01"/>',
  };
  const workIcons = {
    "Payment run": "credit-card", "Supplier review": "building-store", "Commercial review": "scale",
    Budget: "wallet", Invoice: "receipt", "Invoice draft": "receipt", "Bank details": "building-bank",
  };
  const dashboards = new WeakSet();
  let nextId = 0;

  const hash = (href) => typeof href === "string" && href.startsWith("#/");
  const tone = (value) => tones.includes(value) ? value : "neutral";
  const businessDay = new Intl.DateTimeFormat("en-CA", { timeZone: "Asia/Kolkata" });
  const timeFormat = new Intl.DateTimeFormat("en-IN", { hour: "2-digit", minute: "2-digit", hourCycle: "h23", timeZone: "Asia/Kolkata" });
  const numberFormat = new Intl.NumberFormat("en-IN");

  function date(value) {
    return UI.date(value);
  }

  function dateTime(value) {
    const day = date(value);
    if (day === "—" || /^\d{4}-\d{2}-\d{2}$/.test(value)) return day;
    return day + ", " + timeFormat.format(new Date(value)) + " IST";
  }

  function text(value) {
    return UI.displayText(value);
  }

  function person(value) {
    const name = String(value ?? "").trim();
    return /^(?:(?:asked by|approver:?)\s+)?(?:(?:login|user)\s*[:#]?\s*)?(?:U\d+|\d+)(?:\s+at stop)?$/i.test(name) ? "" : name;
  }

  function paise(value) {
    const parts = /^([+-]?)(\d+)(?:\.(\d{1,2}))?$/.exec(String(value).trim());
    if (!parts) return null;
    const [, sign, whole, fraction = ""] = parts;
    return BigInt(sign + whole + fraction.padEnd(2, "0"));
  }

  function inr(value) {
    if (value == null) return "—";
    const absolute = value < 0n ? -value : value;
    const fraction = String(absolute % 100n).padStart(2, "0");
    return UI.money(`${value < 0n ? "-" : ""}${absolute / 100n}.${fraction}`);
  }

  function icon(key) {
    return Object.hasOwn(icons, key) ? `<svg viewBox="0 0 24 24" width="24" height="24" fill="none" stroke="currentColor"
      stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">${icons[key]}</svg>` : "";
  }

  function infoIcon(info) {
    return info ? `<span class="dash-info" role="img" tabindex="0" title="${esc(text(info))}" aria-label="${esc(text(info))}">${icon("info")}</span>` : "";
  }

  const routineTiles = new Set(["requests-to-buy", "quotes-to-compare", "orders-to-accept", "invoices-due", "payment-runs",
    "deliveries", "goods", "waiting", "pending", "pending-service", "approvals", "awaiting",
    "Quotes to review", "Touchless this month", "Payment runs to review"]);

  function tile({ key, label, value, href, history, change, note = "", sub = note, status = "", info, title = label, tone = "",
    delta = "", deltaHref = "", compact = false, empty = false }) {
    const attention = /^(?:danger|red|warning|amber)$/.test(tone);
    const figureValue = /^\s*₹?\s*([\d,]+(?:\.\d+)?)/.exec(String(value))?.[1];
    const normalWork = routineTiles.has(key) || routineTiles.has(label);
    const colour = attention && !normalWork && /[1-9]/.test(figureValue || "") ? tone : "";
    const badNews = colour === "danger" || colour === "red";
    const nextStep = badNews ? (sub && sub !== info ? sub : hash(href) ? "Open to review" : "") : "";
    let card = UI.kpi({ label: label || title, value: value ?? "—", sub: status || nextStep || (compact ? "" : sub), href: hash(href) ? href : "", tone: colour,
      delta, deltaHref: hash(deltaHref) ? deltaHref : "" });
    if (compact && !status && !nextStep && sub && card.startsWith("<a ")) {
      const supporting = [text(sub), text(delta)].filter(Boolean).join(" · ");
      const name = [UI.sentenceCase(label || title), text(value ?? "—"), supporting].join(" ");
      card = card.replace(/^<a /, () => `<a aria-label="${esc(name)}" `);
    }
    const trend = history?.filter(Number.isFinite).length > 1 ? "7-day trend: " + history.map((n) => n ?? "—").join(", ") : "";
    const weekly = Number.isFinite(change?.delta) ? "Weekly change: " + change.delta : "";
    const detail = [...new Set([compact ? sub : "", info, trend, weekly, compact ? delta : ""].filter(Boolean))].join(" · ");
    return `<div class="dash-figure${compact ? " dash-figure-compact" : ""}${empty ? " dash-figure-empty" : ""}${nextStep ? " dash-figure-action" : ""}"${info ? ` title="${esc(text(info))}"` : ""}>${card}${infoIcon(detail)}</div>`;
  }

  const figure = (options) => tile({ ...options, compact: true });

  function figures(items, label = "Work queues", visible = 4) {
    installStyles();
    if (items.length <= visible) return UI.kpiRow(items, label);
    const id = `dash-figures-${++nextId}`;
    return `<div class="dash-figures"><div class="dash-figures-top">${visible ? UI.kpiRow(items.slice(0, visible), label) : ""}
      <button type="button" class="btn btn-sm" data-dash-figures="${esc(label)}" aria-expanded="false" aria-controls="${id}">
        More figures ${icon("chevron")}</button></div>
      <div id="${id}" hidden>${UI.kpiRow(items.slice(visible), visible ? "More figures" : label)}</div></div>`;
  }

  function disclosure(key, title, body, cls, heading = false) {
    const label = heading ? `<h2>${esc(title)}${icon("chevron")}</h2>` : `${esc(title)}${icon("chevron")}`;
    return `<details class="${cls} dash-disclosure" data-dash-secondary="${esc(key)}" open>
      <summary>${label}</summary>${body}</details>`;
  }

  function secondary(key, title, body) {
    return body ? disclosure(key, title, body, "dash-section", true) : "";
  }

  function section({ title, context = "", info, body, controls = "", filters = "", emphasis = false, secondary: key }) {
    const metadata = [context, info].filter(Boolean).join(" · ");
    const filterBar = filters ? `<div class="dash-block-filters">${filters}</div>` : "";
    if (key) {
      const extras = metadata || controls ? `<div class="dash-section-head dash-section-extras">${infoIcon(metadata)}${controls}</div>` : "";
      return secondary(key === true ? title : key, title, extras + filterBar + body);
    }
    return `<section class="dash-section${emphasis ? " dash-section-lead" : ""}">
      <header class="dash-section-head"><div class="dash-section-label"><h2>${esc(title)}</h2>${infoIcon(info)}
        ${context ? `<span class="dash-context">${esc(text(context))}</span>` : ""}</div>
      ${controls}</header>${filterBar}${body}</section>`;
  }

  function related(body) {
    return body ? disclosure("related-work", "Related work", `<div class="dash-grid">${body}</div>`, "dash-related") : "";
  }

  function moreRows(label, body) {
    return `<details class="dash-list-more dash-disclosure"><summary class="dash-list-foot dash-text-link">
      <span class="dash-list-all">${esc(label)}</span><span class="dash-list-less">Show fewer</span>${icon("chevron")}</summary>${body}</details>`;
  }

  function compactStops(root) {
    for (const lane of root.querySelectorAll(".ap-dashboard .ap-lane:not(.dash-ap-stops):has(> ul .ap-stop-reason)")) {
      const list = lane.querySelector(":scope > ul");
      const rows = [...list.children];
      const total = Number(lane.querySelector(".ap-count")?.textContent.replaceAll(",", "")) || rows.length;
      const report = lane.closest(".ap-dashboard").querySelector('[aria-label="View all Autopilot activity"]')?.getAttribute("href");
      const query = new URLSearchParams(report?.split("?")[1]);
      query.set("tab", "stops");
      query.set("view", "work");
      // The dashboard returns a sample. The Stops report is the existing route to the rest.
      const continuation = total > rows.length && hash(report) ? `<div class="dash-card-links">
        <a class="dash-text-link" href="${esc(report.split("?")[0] + "?" + query)}">Open Stops report</a></div>` : "";
      lane.classList.add("dash-ap-stops");
      list.insertAdjacentHTML("afterend", moreRows(`View all (${numberFormat.format(total)})`,
        (rows.length > 3 ? "<ul></ul>" : "") + continuation));
      if (rows.length > 3) list.nextElementSibling.querySelector("ul").append(...rows.slice(3));
    }
  }

  function selectInsight(root) {
    const visible = [...root.querySelectorAll("[data-dash-ai-choice]")]
      .filter((choice) => !choice.parentElement.closest("details:not([open]), [hidden]"));
    if (!visible.some((choice) => choice.open) && visible.length) visible[0].open = true;
  }

  function singleInsight(root, group) {
    const choices = [...root.querySelectorAll("details[data-dash-ai-choice]")];
    for (const choice of choices) if (choice.children.length === 1) choice.remove();
    const cards = [...root.querySelectorAll("[data-restock-card], [data-dashboard-recommendations] [data-work-card]")]
      .filter((card) => card.querySelector(".ai-card"));
    if (cards.length < 2 && !root.querySelector("[data-dash-ai-choice]")) return;
    for (const card of cards) {
      if (card.parentElement.matches("[data-dash-ai-choice]")) continue;
      const title = card.querySelector(".ai-card-head")?.textContent.trim() || "AI insight";
      const label = card.closest(".work-recs-more-cards") ? title : `More · ${title}`;
      const choice = document.createElement("details");
      choice.name = group;
      choice.dataset.dashAiChoice = "";
      choice.className = "dash-disclosure dash-ai-choice";
      choice.innerHTML = `<summary><span>${esc(label)}</span>` +
        `<span>${esc(`Less · ${title}`)}</span>${icon("chevron")}</summary>`;
      card.before(choice);
      choice.append(card);
    }
    selectInsight(root);
  }

  function installStyles() {
    if (document.getElementById("dashboard-disclosure-styles")) return;
    const style = document.createElement("style");
    style.id = "dashboard-disclosure-styles";
    style.textContent = `
      .suite-kpi-row > :has(> .dash-figure-compact) { display: grid; min-width: 0; }
      .dash-figure-compact { height: auto; min-block-size: 92px; }
      .dash-figure-compact > .kpi { height: auto; min-height: 0; padding-block: 9px; }
      .dash-figure-compact .kpi-main { text-decoration: none; }
      .dash-figure-compact:not(.dash-figure-action) .kpi-sub { overflow: hidden; white-space: nowrap; text-overflow: ellipsis; }
      .dash-figure-compact .kpi-sub:empty { display: none; }
      .dash-figure-compact .kpi-delta:focus-visible { outline-offset: -1px; }
      .dash-figures { display: grid; gap: var(--space-3); min-width: 0; }
      .dash-figures-top { display: flex; gap: var(--space-3); align-items: center; flex-wrap: wrap; }
      .dash-figures-top > .suite-kpi-row { flex: 1 1 min(100%, 36rem); min-width: 0; }
      [data-dash-figures] { margin-inline-start: auto; min-height: 32px; }
      .dash-disclosure > summary { display: flex; align-items: center; justify-content: space-between;
        gap: var(--space-2); min-height: 32px; cursor: pointer; list-style: none; }
      .dash-disclosure > summary::-webkit-details-marker { display: none; }
      .dash-disclosure > summary svg, [data-dash-figures] svg { width: 16px; height: 16px; flex: 0 0 auto; }
      .dash-disclosure[open] > summary :is(svg, .ti-chevron-down),
      [data-dash-figures][aria-expanded="true"] svg { transform: rotate(180deg); }
      .dash-disclosure > summary:focus-visible, [data-dash-figures]:focus-visible { outline: 2px solid var(--color-focus); outline-offset: 2px; }
      .dash-section.dash-disclosure { height: auto; }
      .dash-section.dash-disclosure > summary { padding: var(--space-2) var(--dash-inset, 16px); }
      .dash-section.dash-disclosure > summary:hover { background: var(--color-hover); border-radius: inherit; }
      .dash-section.dash-disclosure > summary h2 { display: flex; align-items: center; justify-content: space-between;
        gap: var(--space-2); width: 100%; margin: 0; font-size: 1rem; font-weight: var(--weight-semibold); }
      .dash-section-extras { padding-block-start: 0; justify-content: end; }
      .dash-section-extras .dash-info { margin-inline-end: auto; }
      .dash-list-more > summary { justify-content: start; }
      .dash-list-more:not([open]) .dash-list-less, .dash-list-more[open] .dash-list-all,
      .dash-ai-choice:not([open]) > summary > span:nth-child(2), .dash-ai-choice[open] > summary > span:first-child { display: none; }
      .dash-card-links { display: flex; justify-content: end; flex-wrap: wrap; gap: var(--space-2) var(--space-3);
        border-top: 1px solid var(--dash-border); padding: var(--space-1) var(--dash-inset); }
      .dash-ap-stops .dash-list-more > summary { padding-inline: 0; }
      .dash-ap-stops .dash-card-links { padding-inline: 0; }
      .dash-ap-stops .ap-stop-reason { display: block; }
      .dash-ap-stops li > a:is(.document-number, .doc-no) { font-weight: var(--weight-medium); text-decoration: none; }
      .dash-ap-stops li > a:is(.document-number, .doc-no):hover { text-decoration: underline; }
      .dash-ap-stops:has(> details:not([open])) > ul > li {
        display: grid; grid-template-columns: fit-content(66%) minmax(0, 1fr); align-items: center;
        min-height: 32px; padding-block: var(--space-1); }
      .dash-ap-stops:has(> details:not([open])) > ul > li > :is(.document-number, .doc-no, .ap-stop-reason) {
        min-width: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
      .dash-ap-stops:has(> details:not([open])) > ul > li > .ap-muted { display: none; }
      .dash-ai-choice > summary { color: var(--color-link); font-size: var(--text-sm); }
      .dash-ai-choice[open] > summary { margin-block-end: var(--space-1); }
    `;
    document.head.append(style);
  }

  function polish(root, page, me = Auth.me) {
    if (dashboards.has(root)) return;
    dashboards.add(root);
    installStyles();
    const prefix = `procureos_dashboard:${me?.tenant}:${me?.user_id}:${page}:`;
    const preferences = new Map();
    const figureGroups = new Set();
    const applied = new WeakMap();
    const group = `dash-insights-${++nextId}`;
    const preference = (key) => {
      if (!preferences.has(key)) {
        let value;
        try { value = localStorage.getItem(prefix + key); } catch { /* storage blocked */ }
        preferences.set(key, value == null ? undefined : value === "open");
      }
      return preferences.get(key);
    };
    const remember = (key, open) => {
      preferences.set(key, open);
      try { localStorage.setItem(prefix + key, open ? "open" : "closed"); } catch { /* storage blocked */ }
    };
    const setOpen = (details, open) => {
      applied.set(details, open);
      if (details.open !== open) details.open = open;
    };
    const showFigures = (button, open) => {
      button.setAttribute("aria-expanded", String(open));
      root.querySelector(`#${button.getAttribute("aria-controls")}`).hidden = !open;
    };
    let frame;
    function update() {
      frame = undefined;
      if (!root.isConnected) return;
      completeDashboardLayout(root, page);
      singleInsight(root, group);
      compactStops(root);
      for (const button of root.querySelectorAll("[data-dash-figures]")) showFigures(button, figureGroups.has(button.dataset.dashFigures));
      const automatic = [];
      for (const details of root.querySelectorAll("[data-dash-secondary]")) {
        const saved = preference(details.dataset.dashSecondary);
        setOpen(details, saved ?? true);
        if (saved === undefined) automatic.push(details);
      }
      // Measure all unconfigured cards open against the 900px desktop design viewport.
      const fits = root.getBoundingClientRect().bottom + window.scrollY <= 900;
      for (const details of automatic) setOpen(details, fits || details.contains(document.activeElement));
    }
    const schedule = () => { if (frame === undefined) frame = requestAnimationFrame(update); };
    new MutationObserver((changes) => {
      if (changes.some(({ target, addedNodes, removedNodes }) =>
        target.matches?.("[data-work-recs-body]") || [...addedNodes, ...removedNodes].some((node) => node.nodeType === 1))) schedule();
    }).observe(root, { childList: true, subtree: true, attributeFilter: ["hidden"] });
    const resize = new ResizeObserver(([entry]) => {
      if (entry.contentRect.width && entry.contentRect.width !== width) schedule();
      width = entry.contentRect.width;
    });
    let width;
    resize.observe(root);
    root.addEventListener("toggle", ({ target }) => {
      if (target.matches("[data-dash-secondary]") && applied.get(target) !== target.open) {
        applied.set(target, target.open);
        remember(target.dataset.dashSecondary, target.open);
      }
      if (target.matches(".work-recs-more-cards")) selectInsight(root);
    }, true);
    root.addEventListener("click", (event) => {
      const button = event.target.closest("[data-dash-figures]");
      if (!button) return;
      const open = button.getAttribute("aria-expanded") !== "true";
      if (open) figureGroups.add(button.dataset.dashFigures);
      else figureGroups.delete(button.dataset.dashFigures);
      showFigures(button, open);
    });
    schedule();
  }

  function filters({ label, items }) {
    return UI.filterChips({ label, items });
  }

  const purposes = {
    buyer: "Turn approved requests into orders and keep suppliers on time",
    manager: "Review approvals, unblock purchasing and watch budgets",
    director: "Decide escalations and keep spending and supply on track",
    operations: "Keep production supplied and incoming goods moving",
    planner: "Check material cover and spot production orders at risk",
    storekeeper: "Check stock, receive deliveries and issue materials",
    quality: "Inspect incoming goods and resolve quality holds",
    requester: "Raise requests and track what is coming",
    finance: "Review payment runs and keep supplier payments on time",
    payment_preparer: "Prepare payment runs and check settlement",
    ap: "Check supplier invoices and resolve payment blocks",
    admin: "Keep company setup, integrations and scheduled jobs running",
    work: "See what needs your attention today",
  };

  function heading(_me, today, fallback, count, { place = "", role = WorkViews.active(), guide = true } = {}) {
    const purpose = purposes[role] || (["plant_head", "purchase_manager", "approver"].includes(role) ? purposes.manager : fallback);
    const recommendations = typeof WorkRecommendations !== "undefined" && Auth.can(...WorkRecommendations.permissions);
    return `<div class="dash-identity"><div class="dash-heading-context">
      <span class="dash-context"><time datetime="${esc(today)}">${esc(date(today))}</time>${place ? " · " + esc(place) : ""}</span>
      ${count == null ? "" : `<span class="dash-context">${esc(plural(count, "decision"))} waiting</span>`}
      ${guide ? '<button type="button" class="btn btn-sm btn-ghost" data-guide-dashboard>Guide me</button>' : ""}
      ${guide && recommendations ? `<a class="btn btn-sm btn-ghost" href="${WorkRecommendations.links}">Recommendations</a>` : ""}</div>
      <h1>${esc(purpose || purposes.work)}</h1></div>`;
  }

  const dashboardActions = {
    buyer: [["Source approved requests", "purchasing-workbench/requisitions?tab=approved"], ["Open quotations", "rfqs"]],
    manager: [["Open approvals", "decisions"]],
    operations: [["Check stock for open orders", "material-requests/store-check", "material.manage"],
      ["Open plan tracker", "material-planning/plan-tracker"], ["Open inspections", "quality-inspection"]],
    planner: [["Open plan tracker", "material-planning/plan-tracker"]],
    storekeeper: [["Check stock for open orders", "material-requests/store-check", "material.manage"], ["Receive goods", "goods-receipt/inbound"]],
    quality: [["Open inspections", "quality-inspection"]],
    requester: [["New request", "requisitions/new", "request.create"], ["Open requests", "purchase-requisitions/requisitions"]],
    finance: [["Propose payment run", "payments/due", "payment.propose"], ["Open payment runs", "payments/runs"], ["Open invoices", "invoices"]],
    payment_preparer: [["Propose payment run", "payments/due", "payment.propose"], ["Open payment runs", "payments/runs"]],
    ap: [["Upload invoices", "invoices?tab=drafts", "invoice.book"], ["Open invoices", "invoices"]],
    admin: [["Continue onboarding", "company-setup", () => Nav.inOnboarding()], ["Open configuration", "configuration"]],
    work: [["Open exceptions", "exceptions"]],
  };

  function mainAction(role) {
    const actions = dashboardActions[role] || dashboardActions.manager;
    const action = actions.find(([, route, grant]) => (typeof grant === "function" ? grant() : !grant || Auth.can(grant))
      && !Router.resolve(`#/${route}`).restricted);
    return action ? `<a class="btn btn-primary" href="#/${esc(action[1])}">${esc(action[0])}</a>` : "";
  }

  function homeHeader(role, today) {
    return `<header class="dash-header page-header dash-home-header">${heading(Auth.me, today, "", null, { role, guide: false })}
      ${UI.pageActions(mainAction(role))}</header>`;
  }

  function completeDashboardLayout(root, role) {
    if (!root.classList.contains("role-dashboard")) return;
    const header = root.querySelector(".dash-header");
    if (!header || header.classList.contains("dash-home-header")) return;
    if (role === "admin" && !header.querySelector(".dash-identity")) {
      header.querySelector("h1")?.insertAdjacentHTML("afterend", heading(Auth.me, businessToday(), "", null, { role }));
      if (header.querySelector(".dash-identity")) header.querySelector(":scope > h1")?.remove();
    }
    if (!header.querySelector(".btn-primary:not([hidden])")) {
      const actions = header.querySelector(":scope > .page-actions");
      const action = mainAction(role);
      if (actions) actions.insertAdjacentHTML("beforeend", action);
      else header.insertAdjacentHTML("beforeend", UI.pageActions(action));
    }
    // The administration home uses the money dashboard without a side column.
    const grid = role === "admin" && root.querySelector(":scope > .dash-grid:has(> [data-money-figures])");
    const work = grid && grid.querySelector(':scope > [data-money-card="work"]');
    if (work) {
      work.insertAdjacentHTML("beforebegin", '<div class="dash-slot suite-buyer-columns"><div class="suite-buyer-side"></div></div>');
      const columns = work.previousElementSibling;
      const side = columns.firstElementChild;
      columns.prepend(work);
      const outlet = root.querySelector("[data-dashboard-recommendations]");
      if (outlet) side.append(outlet);
      else side.innerHTML = "<div data-dashboard-recommendations></div>";
      WorkRecommendations.attachDashboard(root);
    }
    const priority = ".suite-buyer-columns > .dashboard-stack > .dash-section-lead, .suite-buyer-side > [data-dashboard-recommendations]";
    for (const item of root.querySelectorAll(priority)) {
      const column = item.parentElement;
      if (column.firstElementChild !== item) column.prepend(item);
    }
  }

  function workIcon(number, type) {
    const document = UI.documentInfo(String(number).match(UI.documentPattern())?.[0]);
    const glyph = (Object.hasOwn(workIcons, type) ? workIcons[type] : document?.icon) || "clipboard-check";
    const tint = glyph === "messages" ? " is-ai" : glyph === "file-invoice" ? " is-info" : "";
    return `<span class="dashboard-work-icon${tint}" aria-hidden="true"><i class="ti ti-${glyph}"></i></span>`;
  }

  function workRow(row, showIcon = false) {
    const item = text(row.item);
    const state = text(row.badge);
    const actionLabel = row.action || "Open";
    const receivedQuote = state === "Check quote" && actionLabel === "Check quote";
    const badge = receivedQuote ? "Quote received" : state;
    const action = receivedQuote ? "Compare" : actionLabel;
    const reason = text(row.reason);
    const counterparty = text(row.counterparty);
    const owner = person(row.owner);
    const due = row.actionDue || row.due;
    const short = String(due || "").slice(0, 4) === (row.today || businessToday()).slice(0, 4);
    const day = UI.date(due, { short });
    const dueLabel = row.dueLabel || (row.cutoff ? "Cutoff" : "Due");
    const overdue = day !== "—" && (row.overdue || row.timeTone === "danger" || businessDay.format(new Date(due)) < (row.today || businessToday()));
    const time = day === "—" ? text(row.time || row.timeTitle || (row.overdue ? "Overdue" : "")) : `${dueLabel} ${day}`;
    const amount = row.amount == null || row.amount === "" ? "—" : /^[-+]?\d+(?:\.\d+)?$/.test(String(row.amount))
      ? UI.wholeMoney(row.amount) : text(row.amount) || "—";
    const timeTitle = [overdue && "Overdue", row.timeTitle || [day !== "—" && `${dueLabel} ${date(due)}`, row.time].filter(Boolean).join(" · ")]
      .filter(Boolean).join(" · ");
    const timeLabel = `<span class="dash-row-time" data-tone="${overdue ? "danger" : "neutral"}" title="${esc(text(timeTitle || time))}">${esc(time)}${overdue ? '<span class="sr-only"> (overdue)</span>' : ""}</span>`;
    const status = badge ? UI.statusChip(badge, { danger: "blocked", warning: "waiting", info: "info", success: "done" }[tone(row.tone)]) : "";
    const number = row.record || "";
    const title = item || number || row.documentType || state || "Work item";
    const linked = hash(row.href);
    const primary = row.primary || row.urgent || overdue || row.tone === "danger";
    const details = text(row.context ?? reason);
    const context = counterparty || (row.showReason && details === reason ? "" : details.split(" · ")[0]);
    const labelOptions = { type: row.documentType, contextTitle: [...new Set([context, details, reason].filter(Boolean))].join(" · ") };
    const label = row.linkOnly ? UI.recordLabel(title, number, context, labelOptions) : UI.recordButton(title, number, context, labelOptions);
    const iconTile = row.icon || (showIcon ? workIcon(number, row.documentType) : "");
    return `<li class="dash-row" data-dash-row
      data-title="${esc(title)}" data-number="${esc(number)}" data-reason="${esc(reason)}" data-owner="${esc(owner)}" data-counterparty="${esc(counterparty)}"
      data-amount="${esc(row.amount == null || row.amount === "" ? "" : amount)}" data-due="${esc(due)}" data-age="${esc(row.time)}" data-decision-id="${esc(row.decisionId || "")}"
      data-href="${esc(row.href)}" data-action="${esc(row.action ? action : "Open document")}" data-next-step="${esc(text(row.nextStep))}">
      ${row.checkbox ? `<div class="dash-row-check">${row.checkbox}</div>` : ""}
      <div class="dash-row-content">${iconTile}${label}${row.showReason ? DecisionTrail.reasonLine(reason || row.nextStep) : ""}</div>
      <div class="dash-row-status" title="${esc(badge)}">${status}</div>
      <div class="dash-row-meta"><strong class="dash-row-amount" title="${esc([amount, row.amountTitle].filter(Boolean).join(" · "))}">${esc(amount)}</strong>${timeLabel}</div>
      <div class="dash-row-controls">${row.actionHtml || (linked ? `<a class="btn btn-sm btn-secondary dash-row-action" href="${esc(row.href)}"
        aria-label="${esc(action + " " + (number || title))}">${esc(action.split(" ")[0])}</a>` : "")}</div>
      ${row.progress ? `<div class="dash-row-progress">${row.progress}</div>` : ""}
    </li>`;
  }

  function preview(event, root, { decisions, onDecision, onReceipt } = {}) {
    const row = event.target.closest("[data-dash-row]");
    const opener = row?.querySelector("[data-row-open]");
    const direct = event.target.closest("a");
    if (!opener || direct && (!direct.matches(".dash-row-action") || event.ctrlKey || event.metaKey || event.shiftKey || event.altKey) ||
        event.target.closest("input, select, summary, [data-record-preview]") ||
        (event.target.closest("button") && !event.target.closest("[data-row-open]"))) return false;
    if (direct) event.preventDefault();
    const { title, number, owner, reason, counterparty, amount, age, decisionId, href, action, due, nextStep } = row.dataset;
    const complete = (item) => {
      if (onDecision) onDecision(item);
      else row.remove();
    };
    const update = (record) => {
      if (!record.status) return;
      row.querySelector(".dash-row-status").innerHTML = statusBadge(record.status);
      if (record.status !== "draft" && record.status !== "returned") row.querySelector(".draft-submit")?.remove();
    };
    openRow(root, { title, number, owner, reason, counterparty, amount, href,
      status: row.querySelector(".pill")?.outerHTML, nextStep: nextStep || action,
      facets: [["Due", due ? esc(date(due)) : ""], ["Timing", esc(age)]] },
    opener, { decision: decisions?.find((item) => item.identity === decisionId),
      lookupDecision: !decisions ? decisionId : "", onDecision: complete, onUpdate: update, onReceipt });
    return true;
  }

  function openRow(root, options, opener, { decision, lookupDecision = "", onDecision, onUpdate, onReceipt } = {}) {
    const page = UI.recordPage(decision?.link) || UI.recordPage(options.href);
    if (page && !Router.resolve?.(page)?.restricted) { // a record opens as its full page, never a half-page panel
      window.location.hash = page;
      return;
    }
    if (decision && decision.kind !== "store_check") {
      DecisionsView.open(root, decision, opener, onDecision);
      return;
    }
    const match = String(options.number || "").match(UI.documentPattern());
    const no = match?.[0] || "";
    const [path, query] = String(options.href || "").split("?");
    const params = new URLSearchParams(query);
    if (path === "#/services" && params.get("po") === no && params.has("line")) {
      DecisionsView.open(root, { kind: "service_confirmation", kind_label: "Service confirmation",
        record: `${no} line ${params.get("line")}`, link: options.href, detail: options.reason, owner: options.owner },
      opener, onDecision);
      return;
    }
    if (no.startsWith("SC-") && Auth.can("material.manage") && StoreCheckView.openPreview) {
      void StoreCheckView.openPreview(root, no, opener, onDecision);
      return;
    }
    if (no.startsWith("PO-") && options.href?.startsWith("#/goods-receipt/inbound") && Auth.can("grn.create")) {
      window.location.hash = `#/goods-receipt/inbound/${encodeURIComponent(no)}`; // the receive page, never a panel
      return;
    }
    if (!lookupDecision && onUpdate) {
      const record = { id: no, title: options.title, supplier: options.counterparty || options.title };
      const isRecord = (route) => path === `#/${route}/${encodeURIComponent(no)}`;
      const openRecord = no && (isRecord("purchase-orders") && ((settings) => PurchaseOrdersView.previewOrder(no, opener, settings)) ||
        isRecord("rfqs") && ((settings) => RfqsView.previewRfq(no, opener, settings)) ||
        isRecord("requisitions") && ((settings) => RequisitionsView.previewRequest(no, opener, settings)) ||
        isRecord("invoices") && ((settings) => InvoicesView.previewInvoice(settings.host, record, opener, null, onUpdate)) ||
        isRecord("quality-inspection/pending") && Auth.can("grn.inspect") && ((settings) =>
          ReceivingView.previewReceipt(settings.host, record, opener, "pending", (receipt) => {
            if (receipt.inspection !== "pending") onDecision?.();
            else onUpdate(receipt);
          })));
      if (openRecord) {
        let host = root.querySelector(":scope > [data-dashboard-preview]");
        if (!host) {
          host = document.createElement("div");
          host.dataset.dashboardPreview = "";
          root.append(host);
        }
        void openRecord({ host, row: record, onUpdate });
        return;
      }
    }
    const insight = options.insight || UI.insight({ summary: options.reason });
    const base = { id: "dashRecord", items: "", activity: [], ...options, number: no || options.number, insight };
    const trail = no && DecisionTrail.recordFromHref(options.href, no);
    const panel = UI.openPreview(root, base, { opener });
    const mountTrail = () => {
      if (!trail) return;
      const outlet = document.createElement("div");
      panel.querySelector(".suite-side-body").append(outlet);
      void DecisionTrail.mount(outlet, trail);
    };
    mountTrail();
    TrackView.bindItems(panel);
    const showError = (message) => {
      if (!panel.isConnected) return;
      panel.querySelector(".suite-side-body").insertAdjacentHTML("afterbegin", UI.recordEmpty(message));
    };
    const load = async () => {
      if (path === "#/audit-jobs/failed-jobs" && params.has("taskId")) {
        const cases = await API.getJSON("/api/exceptions?kind=job_failed");
        if (!panel.isConnected) return;
        const job = cases.rows.find((row) => String(row.task_id) === params.get("taskId"));
        if (!job) { showError("This job is no longer waiting for review."); return; }
        ExceptionsView.preview(root, job, opener, (result) => {
          if (result.status === "Reassigned") onUpdate?.(result);
          else onDecision?.();
        });
        return;
      }
      if (path === "#/quality-holds/holds" && params.has("hold")) {
        const getHold = async () => (await API.getJSON("/api/inventory/holds")).holds
          .find((hold) => String(hold.id) === params.get("hold"));
        const hold = await getHold();
        if (!panel.isConnected) return;
        if (!hold) { showError("This stock hold is closed."); return; }
        const openHold = (row) => ReturnsView.previewHold(root, row, opener, async () => {
          try {
            const latest = await getHold();
            const active = root.querySelector("#hold-preview");
            if (!active) return;
            if (latest && Number(latest.left_qty) > 0) openHold(latest);
            else {
              UI.refreshPanel(active, { id: "hold-preview", ...ReturnsView.holdRecord(row),
                status: UI.statusChip("Closed", "done"), nextStep: "View inventory" });
              onDecision?.();
            }
          } catch { UI.toast("Stock updated. Reload to refresh the hold.", "info"); }
        });
        openHold(hold);
        return;
      }
      if (lookupDecision) {
        const queue = await approvals(API);
        if (!panel.isConnected) return;
        const match = queue.items.find((item) => item.identity === lookupDecision) ||
          queue.items.find((item) => item.record === (no || options.number) && item.link === options.href);
        if (match) {
          DecisionsView.open(root, match, opener, onDecision);
          return;
        }
        showError(queue.error ? "Available decisions could not load." : "This decision is no longer waiting for you.");
      }
      if (!/^(?:MO|MR|REQ|RFQ|PO|GRN|SRN|PI|INV|PR|PAY)-/.test(no) || !Auth.can("track.view")) return;
      const data = await TrackView.previewData(no);
      if (!panel.isConnected) return;
      UI.refreshPanel(panel, { ...base, ...data, items: data.items || base.items, activity: data.activity.length ? data.activity : base.activity,
        owner: base.owner || data.owner, amount: base.amount || data.amount, facets: [...new Map([...(base.facets || []), ...(data.facets || [])])],
        insight: data.insight || insight, nextStep: base.nextStep || data.nextStep });
      mountTrail();
      TrackView.bindItems(panel);
    };
    void load().catch((error) => showError(error?.status === 403 ? "Additional document details are restricted." :
      "Additional document details could not load."));
  }

  function notice(error, empty, partial = false) {
    if (!error) return empty ? `<p class="dash-empty">${esc(empty)}</p>` : "";
    return `<p class="dash-empty" role="status">${partial ? "Some records could not load." : "Unable to load records. Reload the page to try again."}</p>`;
  }

  function workList({ rows, preview = false, limit = preview ? 6 : rows.length, viewAllHref, viewAllLabel, empty = "No matching records", error, showReason = false }) {
    if (!rows.length) return notice(error, empty);
    const selectable = rows.some((row) => row.checkbox);
    const first = rows.find((row) => !row.linkOnly && hash(row.href));
    const list = (items) => `<ul class="dash-work-list${selectable ? " dash-work-selectable" : ""}">${items.map((row) =>
      workRow({ ...row, showReason: row.showReason ?? showReason, primary: row === first || row.primary }, true)).join("")}</ul>`;
    const label = viewAllLabel || `View all (${rows.length})`;
    const all = hash(viewAllHref) ? `<div class="dash-list-foot"><a class="dash-text-link" href="${esc(viewAllHref)}">${esc(label)}${icon("arrow")}</a></div>` :
      preview && rows.length > limit ? moreRows(label, list(rows.slice(limit))) : "";
    return list(rows.slice(0, limit)) + notice(error, "", true) + all;
  }

  function scaleFor(points, currency = false) {
    const high = Math.max(1, ...points.map((point) => point.size));
    const unit = 10 ** Math.floor(Math.log10(Math.max(1, high / 4)));
    const intervals = high / (4 * unit);
    const step = (currency ? [1, 2, 2.5, 5, 10].find((n) => n >= intervals) || 10 : Math.ceil(intervals)) * unit;
    const max = Math.ceil(high / step) * step;
    return { max, ticks: Array.from({ length: Math.round(max / step) + 1 }, (_, index) => index * step) };
  }

  function rupeeTick(value) {
    for (const [divisor, suffix] of [[1e7, "Cr"], [1e5, "L"], [1e3, "K"]]) {
      if (value >= divisor) return `₹${numberFormat.format(value / divisor)}${suffix}`;
    }
    return `₹${numberFormat.format(value)}`;
  }

  function chartMark(point, index, max, body) {
    const linked = hash(point.href);
    const tag = linked ? "a" : "div";
    const caption = (point.fullLabel || point.label) + " · " + pointValue(point);
    const markTone = point.tone && tone(point.tone);
    const colour = markTone === "neutral" ? "muted" : markTone || "chart-" + (index % 5 + 1);
    return `<${tag} class="dash-mark" ${linked ? `href="${esc(point.href)}" aria-label="${esc(caption)}"` : ""} title="${esc(caption)}"
      style="--dash-proportion:${100 * (point.size ?? 0) / max}%;--dash-mark:var(--dash-${colour})">
      ${body}</${tag}>`;
  }

  function pointValue(point) {
    return point.text == null ? (point.size == null ? "—" : numberFormat.format(point.size)) : text(point.text);
  }

  function barChart(points, axis, max, ticks, stacked) {
    const currency = axis === "₹";
    const tickText = currency ? rupeeTick : (value) => numberFormat.format(value);
    return `<div class="dash-bars${stacked ? " dash-bars-stacked" : ""}">${points.map((point, index) => chartMark(point, index, max,
      `<span class="dash-bar-label">${esc(point.label)}</span><span class="dash-bar-track" aria-hidden="true"><span></span></span>
      <strong class="dash-mark-value">${esc(pointValue(point))}</strong>`)).join("")}
      <div class="dash-bar-axis" aria-hidden="true"><div class="dash-bar-ticks">${ticks.map((tick) => `<span>${esc(tickText(tick))}</span>`).join("")}</div>
        ${currency ? "" : `<span>${esc(axis)}</span>`}</div></div>`;
  }

  function columnChart(points, axis, max, ticks) {
    return `<div class="dash-columns"><span class="dash-axis-title">${esc(axis)}</span>
      <div class="dash-column-grid" style="--dash-columns:${points.length}">
        <div class="dash-column-axis" aria-hidden="true">${ticks.map((tick) =>
          `<span class="dash-column-tick" style="--dash-position:${100 * tick / max}%"><span>${numberFormat.format(tick)}</span></span>`).join("")}</div>
        ${points.map((point, index) => chartMark(point, index, max, `<span class="dash-column-track">
          <span class="dash-column-fill" aria-hidden="true"></span>${point.size > 0 ? `<strong class="dash-mark-value">${esc(pointValue(point))}</strong>` : ""}</span>
          <span class="dash-column-label">${esc(point.label)}${point.size > 0 ? "" : ` <strong class="dash-mark-value dash-zero-value">· ${esc(pointValue(point))}</strong>`}</span>`)).join("")}
      </div></div>`;
  }

  // Points use {label, fullLabel?, size, text?, href?, tone?}; size is a nonnegative number.
  function chart({ title, context, info, points, orientation = "bar", axis, error, empty, stacked = false, secondary }) {
    const { max, ticks } = scaleFor(points, axis === "₹" && orientation === "bar");
    const hasMarks = points.some((point) => point.size > 0);
    const plot = hasMarks ? (orientation === "column" ? columnChart(points, axis, max, ticks) : barChart(points, axis, max, ticks, stacked)) :
      `<div class="dash-chart-summary">${points.map((point, index) => chartMark(point, index, max,
        `<span>${esc(point.label)}</span><strong class="dash-mark-value">${esc(pointValue(point))}</strong>`)).join("")}
        ${points.length ? "" : notice(error, empty || "No matching records")}</div>`;
    return section({ title, context, info, secondary, body: plot + notice(points.length && error, "", true) });
  }

  // All personal approval surfaces use these rows. Record reads enrich the list and
  // check named decisions. A proposal's permission alone does not assign a named step.
  const decisionRoutes = { request_approval: "requisitions", order_approval: "purchase-orders", award: "rfqs",
    invoice_authorise: "invoices", invoice_approve: "invoices", "payment_run.approve": "payment-runs" };
  const proposalRecords = {
    "rfq.award_approve": ["rfqs", "rfq_no"], "rfq.award_short": ["rfqs", "rfq_no", "rfq"],
    "rfq.send": ["rfqs", "rfq_no", "rfq"], "invoice.release_block": ["invoices", "invoice"],
    "payment_run.approve": ["payments", "run_no"], "po.accept_variance": ["purchase-orders", "po_no"],
    "po.reduce_source": ["purchase-orders", "po_no"], "po.supplier_price": ["purchase-orders", "po_no"],
    "po.invoice_price": ["purchase-orders", "po"], "po.short_close": ["purchase-orders", "po_no"],
    "supplier.set_status": ["vendors", "supplier"], "supplier.set_bank": ["vendors", "supplier"],
    "supplier.approve_category": ["vendors", "supplier"], "contract.price_version": ["contracts", "contract"],
    "forward_buy.approve": ["requisitions", "request_no"],
  };

  function recordAt(link, route) {
    const prefix = "#/" + route + "/";
    if (!link?.startsWith(prefix)) return "";
    try { return decodeURIComponent(link.slice(prefix.length).split(/[/?#]/)[0]); }
    catch { return ""; }
  }

  async function approvals(api) {
    const read = async (url) => {
      try { return { data: await api.getJSON(url) }; }
      catch (error) { return { error }; }
    };
    const [queue, workspace, runs] = await Promise.all([
      read("/api/decisions"), read("/api/workspace"), read("/api/payment-runs?mine=true"),
    ]);
    const raw = queue.data?.items || [];
    const proposalsNeeded = raw.some((item) => /^proposal \d+$/i.test(item.record));
    const releaseNeeded = raw.some((item) => item.kind === "invoice.release_block");
    const [proposals, releases] = await Promise.all([
      proposalsNeeded ? read("/api/admin/proposals?status=pending") : {},
      releaseNeeded ? read("/api/exceptions?kind=invoice&mine=true") : {},
    ]);
    const byId = new Map((proposals.data || []).map((row) => [String(row.id), row]));
    let proposalError = proposals.error;
    const named = raw.filter((item) => ["rfq.award_approve", "invoice.release_block"].includes(item.kind));
    const missing = [...new Set(named.map((item) => /^proposal (\d+)$/i.exec(item.record)?.[1]))]
      .filter((id) => id && !byId.has(id));
    await Promise.all(missing.map(async (id) => {
      const result = await read("/api/admin/proposals?status=pending&proposal_id=" + encodeURIComponent(id));
      proposalError ||= result.error;
      for (const row of result.data || []) byId.set(String(row.id), row);
    }));
    const sections = new Map((workspace.data?.sections || []).map((section) => [section.key, section.rows]));
    const ownReleases = new Set((sections.get("releases") || []).map((row) => String(row.id)));
    const releaseRows = new Map((releases.data?.rows || []).filter((row) => row.kind === "invoice" && row.mine).map((row) => [row.ref, row]));
    const recordLink = (route, record) => "#/" + route + "/" + encodeURIComponent(record);
    const candidates = raw.flatMap((item) => {
      const id = /^proposal (\d+)$/i.exec(item.record)?.[1];
      const proposal = byId.get(id);
      const [route, ...fields] = proposalRecords[item.kind] || [];
      const record = route && (recordAt(item.link, route) || fields.map((field) => proposal?.payload?.[field]).find(Boolean) ||
        (proposal?.document && recordAt(proposal.document, route)));
      if (item.kind === "payment_run.approve") return [];
      if (item.kind === "invoice.release_block") {
        const assigned = id ? ownReleases.has(id) : record && releaseRows.has(record);
        if (!assigned && !(workspace.error && record && releaseRows.has(record))) return [];
        if (record && releases.data && !releaseRows.has(record)) return [];
      }
      if (item.kind === "rfq.award_approve" && !record) return [];
      const kind = item.kind === "rfq.award_approve" ? "award" : item.kind;
      const ref = String(record || item.record);
      return [{ ...item, kind, record: ref, link: record ? recordLink(route, ref) : item.link,
        proposal_id: id, proposal, fromAwardProposal: item.kind === "rfq.award_approve",
        owner: releaseRows.get(ref)?.owner }];
    });

    for (const [key, kind, label] of [["bills_to_authorise", "invoice_authorise", "Bill authorisation"],
      ["bills_to_approve", "invoice_approve", "Bill approval"]]) {
      for (const row of sections.get(key) || []) {
        const record = recordAt(row.link, "invoices");
        if (record) candidates.push({ kind, kind_label: label, what: record, record, link: row.link,
          detail: row.label, since: row.since, age_days: 0 });
      }
    }
    for (const row of runs.data || []) {
      if (row.status && row.status !== "proposed") continue;
      candidates.push({ kind: "payment_run.approve", kind_label: "Payment run", record: String(row.id), what: row.id,
        detail: "Scheduled bank run", link: recordLink("payments", row.id), value: row.total, owner: row.owner,
        since: row.created_at, due: row.run_date, age_days: 0 });
    }

    const docs = new Map();
    const checked = await Promise.all(candidates.map(async (item) => {
      const route = decisionRoutes[item.kind];
      if (!route) return { item };
      const url = "/api/" + route + "/" + encodeURIComponent(item.record);
      if (!docs.has(url)) docs.set(url, read(url));
      const { data: doc, error } = await docs.get(url);
      const can = item.kind === "award" ? doc?.award_decision?.can_decide :
        item.kind === "invoice_authorise" ? doc?.can_authorise : ["invoice_approve", "payment_run.approve"].includes(item.kind) ? doc?.can_approve :
          doc?.approval?.can_act;
      if (can === false || item.fromAwardProposal && can !== true) return { error, kind: item.kind };
      return { item: { ...item, doc, value: item.value ?? doc?.total, due: item.due || doc?.run_date }, error, kind: item.kind };
    }));
    const unique = new Map();
    for (const { item } of checked) {
      if (!item) continue;
      const identity = item.kind + ":" + (item.proposal_id && item.kind !== "award" ? item.proposal_id : item.record);
      const previous = unique.get(identity);
      if (!previous || previous.fromAwardProposal && !item.fromAwardProposal) unique.set(identity, { ...item, identity });
    }
    const items = [...unique.values()].sort((a, b) => (b.age_days || 0) - (a.age_days || 0) || a.record.localeCompare(b.record));
    const readError = queue.error || workspace.error || proposalError || releases.error || (runs.error?.status !== 403 && runs.error);
    const detailErrors = new Map(checked.filter((row) => row.error).map((row) => [row.kind, row.error]));
    return { items, as_of: queue.data?.as_of || workspace.data?.as_of, error: readError || detailErrors.values().next().value, detailErrors };
  }

  return { tile, figure, figures, section, secondary, related, moreRows, polish, filters, heading, homeHeader,
    workRow, workList, preview, openRow, chart, date, dateTime, inr, paise, person, text, approvals };
})();
