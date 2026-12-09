/**
 * Contracts and the item price view. Price types are never merged: contract prices, quotes, last paid, history,
 * standard, budget and market evidence each keep their own section. All figures and allowed actions come from the API;
 * a price version changes only through the maker/checker endpoints, never through AI or a browser calculation.
 */

/** A stored percentage as people read it (3.3846 reads 3.4); the figure is the server's, only its digits are cut. */
function contractPct(value) {
  if (value === null || value === undefined || value === "") return "—";
  const n = Number(value);
  return Number.isFinite(n) ? n.toLocaleString(AppConfig.currencyLocale, { maximumFractionDigits: 1 }) : String(value);
}

/** A month the API sends as "2026-11", in words ("Nov 2026"). */
function contractMonth(value) {
  const found = /^(\d{4})-(\d{2})$/.exec(String(value || ""));
  if (!found) return String(value || "");
  return UI.month(value);
}

const PriceView = {
  async open(box, item, location) {
    if (!box) return;
    box.innerHTML = UI.loadingState(4, "Loading the prices of this item.");
    let price;
    try { price = await API.getJSON(`/api/items/${encodeURIComponent(item)}/prices${location ? `?location=${encodeURIComponent(location)}` : ""}`); }
    catch {
      if (document.body.contains(box)) box.innerHTML = UI.errorState({ title: "The prices could not load", text: "Reload the page to try again." });
      return;
    }
    if (!document.body.contains(box)) return;
    const e = escapeHtml;
    const table = (heads, rows) => `<div class="table-wrap"><table class="data-table"><thead><tr>${heads.map((head) => `<th>${head}</th>`).join("")}</tr></thead><tbody>${rows.join("")}</tbody></table></div>`;
    const section = (title, body, sub = "") => `<div class="section-title">${title}</div>${sub ? `<p class="help">${sub}</p>` : ""}${body}`;
    const empty = (text) => `<p class="cell-muted">${text}</p>`;
    const gap = (g) => g.gap_inr !== null
      ? `${UI.money(g.gap_inr, true)} per unit (${e(contractPct(g.gap_pct))}%), ${g.above_thresholds ? "above" : "below"} the thresholds`
      : e(g.why);
    box.innerHTML = UI.card({
      title: `Prices of ${e(price.item.name)} (${e(price.item.code)})${price.location ? ` at ${e(price.location)}` : ""}`,
      actions: '<button type="button" class="btn btn-sm" id="closePriceView">Close</button>',
      body: `${section("Contract prices in force here", price.contract_prices.length ? table(["Contract", "Price", "Market gap"], price.contract_prices.map((contract) => `<tr>
        <td>${e(contract.contract)}<div class="help">Supplier ${e(contract.supplier)} · version ${e(contract.version)} · ${e(contract.where)}</div></td><td>${UI.money(contract.price, true)}</td>
        <td>${gap(contract.market_gap)}<div class="help">${e(UI.ruleWords(contract.market_gap.rule))}</div></td>
      </tr>`)) : empty("No contract price applies here."), "The price in force is the active contract version. The market gap is evidence, not a replacement price.")}
      ${section("Confirmed quotes still valid", price.quotes.length ? table(["RFQ and supplier", "Price", "Valid until"], price.quotes.map((quote) => `<tr><td>${e(quote.rfq)}<div class="help">${e(quote.supplier)}</div></td><td>${UI.money(quote.price, true)}</td><td>${quote.valid_until ? e(UI.date(quote.valid_until)) : "—"}</td></tr>`)) : empty("No valid quote."))}
      ${section("Last price paid", price.last_paid ? `<p>${UI.money(price.last_paid.price, true)} on ${e(price.last_paid.order)}${price.last_paid.date ? `, ${e(UI.date(price.last_paid.date))}` : ""}</p>` : empty("Never ordered."))}
      ${section("Prices paid, last twelve months", price.price_history.length ? table(["Month", "Orders and quantity", "Average", "Range"], price.price_history.map((history) => `<tr><td>${e(contractMonth(history.month))}</td><td>${e(plural(history.orders, "order"))}<div class="help">${e(formatQty(history.qty))} ${e(UI.unit(price.item.uom))}</div></td><td>${UI.money(history.avg_price, true)}</td><td>${UI.money(history.low, true)} – ${UI.money(history.high, true)}</td></tr>`)) : empty("No orders in the last twelve months."))}
      ${section("Standard price", `<p>${price.standard_price ? UI.money(price.standard_price, true) : "Not set"}</p>`)}
      ${section("Budget or target price", `<p class="cell-muted">${e(price.budget_price || "Not set")}</p>`)}
      ${section("Market benchmarks", price.benchmarks.length ? table(["Date and region", "Price", "Source and status", "Counts"], price.benchmarks.map((benchmark) => `<tr><td>${e(UI.date(benchmark.effective_date))}<div class="help">${e(benchmark.region_name)}</div></td><td>${UI.money(benchmark.price, true)}<div class="help">${e(UI.unit(benchmark.uom))}</div></td><td>${e(benchmark.source_name)}<div class="help">${e(ContractsView.BENCHMARK_WORDS[benchmark.status] || benchmark.status)}</div></td><td>${benchmark.counts ? "Yes" : `No: ${e(benchmark.why)}`}</td></tr>`)) : empty("No benchmark on file."), "Benchmarks are evidence only and never set an estimate, contract price or order price.")}`,
    });
    box.querySelector("#closePriceView").addEventListener("click", () => { box.innerHTML = ""; });
  },
};

const ContractsView = {
  forming: false,

  BENCHMARK_WORDS: { verified: "Verified", unverified: "Not verified yet", rejected: "Rejected" },
  BASIS_WORDS: { delivered: "Delivered", ex_works: "Ex works" },

  esc(value) {
    return String(value ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[c]);
  },

  may(permission) {
    return typeof Auth !== "undefined" && typeof Auth.can === "function" && Auth.can(permission);
  },

  statusPill(status) {
    const tones = { active: "approved", draft: "waiting", expired: "held", closed: "draft", cancelled: "held" };
    const words = { active: "Active", draft: "Draft", expired: "Expired", closed: "Closed", cancelled: "Cancelled" };
    const key = String(status || "draft").toLowerCase();
    return UI.statusChip(words[key] || key, tones[key] || "draft");
  },

  /** The server's refusal in words: its `detail` (a sentence, or the list a form check sends), else the fallback. */
  detailText(data, fallback) {
    const d = data && data.detail;
    if (typeof d === "string" && d) return d;
    if (Array.isArray(d) && d.length) return d.map((x) => (x && x.msg) || String(x)).join("; ");
    return fallback;
  },

  /**
   * One write: the button is disabled while it runs and comes back after; a refusal (an Error with the server's words)
   * is written in `note`, beside the button.
   */
  async run(button, note, fn) {
    if (!button || button.disabled) return;
    if (note) note.textContent = "";
    button.disabled = true;
    try {
      await fn();
    } catch (err) {
      const text = err instanceof TypeError ? "The server could not be reached. Nothing was changed." : (err && err.message) || "That did not work.";
      if (note) note.textContent = text;
    } finally {
      if (button.isConnected) button.disabled = false;
    }
  },

  async post(path, body, fallback) {
    const result = await API.postJSON(path, body);
    if (!result.ok) throw new Error(this.detailText(result.data, fallback));
    return result.data;
  },

  prepareDateFields(form, optional = []) {
    form?.querySelectorAll("[data-filter-date]").forEach((field) => {
      if (field.value === "—") field.value = "";
      if (optional.includes(field.name)) field.required = false;
    });
  },

  readForm(form) {
    const values = Object.fromEntries(new FormData(form));
    for (const field of form.querySelectorAll("[data-filter-date]")) {
      const date = UI.filterDate(field.value);
      if (!date && (field.value.trim() || field.required)) {
        UI.fieldError(field, "Enter a date such as 1 Dec 2026.");
        field.focus();
        return null;
      }
      UI.fieldError(field);
      values[field.name] = date;
    }
    const item = form.elements.item_code;
    if (item?.dataset.selectedCode) values.item_code = item.dataset.selectedCode;
    return values;
  },

  itemPicker() {
    return Auth.can("master.view") ? `<div class="req-picker"><label>Item<input name="item_code" autocomplete="off" required></label>
      <ul class="req-picker-options" hidden></ul></div>` : '<label>Item code<input name="item_code" required></label>';
  },

  wireItemPicker(form) {
    const list = form.querySelector(".req-picker-options");
    if (!list) return;
    const input = form.elements.item_code;
    let matches = [];
    const refresh = UI.bindTypeAhead(input, list, () => matches);
    input.addEventListener("input", () => {
      const picked = matches.find((option) => option.label === input.value);
      if (picked) {
        input.dataset.selectedCode = picked.code;
        if (form.elements.uom && !form.elements.uom.value) form.elements.uom.value = picked.unit;
      } else {
        delete input.dataset.selectedCode;
      }
    });
    UI.bindSearch(input, async (query, { isCurrent }) => {
      if (!query || input.dataset.selectedCode) return;
      try {
        const data = await API.getJSON(`/api/masters/items?size=20&search=${encodeURIComponent(query)}`);
        if (!input.isConnected || !isCurrent()) return;
        matches = data.items.map((item) => ({ label: `${item.name} (${item.code})`, detail: UI.unit(item.purchase_uom || item.base_uom),
          code: item.code, unit: item.purchase_uom || item.base_uom }));
        UI.fieldError(input);
        refresh();
      } catch {
        if (input.isConnected && isCurrent()) UI.fieldError(input, "Item search could not load. Enter the item code or try again.");
      }
    });
  },

  backLink() {
    return Router.context?.menu ? "" : UI.backLink("#/contracts", "Contracts");
  },

  async render(container, params) {
    await Labels.load();
    if (params && params.id) return this.detail(container, masterCode(params.id));
    if (Router.context?.tab?.key === "market-prices" || params?.tab === "market") return this.renderMarket(container, params?.benchmark);
    return this.list(container, params?.search);
  },

  async list(container, search = "") {
    UI.loadStyles("/css/supply-base.css");
    this.forming = false;
    container.innerHTML = `
      <div class="page-header page-header-row">
        <h1>Contracts</h1>
        <div class="page-actions">
          ${Router.context?.menu?.key !== "supplier-management" && this.may("price.view") ? '<a class="btn btn-sm" href="#/contracts?tab=market">Market prices</a>' : ""}
          ${this.may("contract.manage") ? '<button type="button" class="btn btn-primary" id="newContractBtn">New contract</button>' : ""}
        </div>
      </div>
      <div id="contractForm"></div>
      <div id="contractRecommendations" class="u-mb-3" hidden></div>
      <div class="buying-list-tools"><div id="contractFilters"></div>
        <div class="table-toolbar"><label class="table-search"><span class="sr-only">Search contracts</span>
          <input id="listSearch" type="search" placeholder="Search contracts" value="${this.esc(search)}"></label></div>
      </div>
      <div id="tableWrap">${UI.skeletonRows(4, "Loading contracts")}</div>
      <div id="contractPreview"></div>`;
    const wrap = container.querySelector("#tableWrap");
    const searchInput = container.querySelector("#listSearch");
    container.querySelector("#newContractBtn")?.addEventListener("click", () => this.onboarding(container.querySelector("#contractForm")));
    void this.mountMarketReview(container.querySelector("#contractRecommendations"));
    try {
      const rows = await API.listContracts();
      if (!wrap.isConnected) return;
      const today = businessToday();
      const expiry = businessDate(90);
      const views = [
        ["active", "Active", (row) => row.status === "active"],
        ["expiring", "Expiring soon", (row) => row.status === "active" && row.end_date >= today && row.end_date <= expiry],
        ["draft", "Drafts", (row) => row.status === "draft"],
        ["all", "All", () => true],
      ];
      let current = Router.context?.params.tab || "all";
      if (!views.some(([key]) => key === current)) current = "all";
      const chips = container.querySelector("#contractFilters");
      const markets = new Map();
      const comparisons = rows.filter((row) => row.status === "active");
      let table;
      const drawSummary = () => {
        const groups = views.map(([key, label, matches]) => ({ key, label, count: rows.filter(matches).length, active: key === current }));
        chips.innerHTML = UI.filterChips({ label: "Contract status", items: groups });
      };
      const draw = () => {
        drawSummary();
        const shown = rows.filter(views.find(([key]) => key === current)[2]);
        wrap.innerHTML = UI.dataTable({
          label: "Contracts", open: true, minWidth: 900,
          columns: [
            { key: "contract", label: "Contract no.", width: 180 },
            { key: "supplier", label: "Supplier" },
            // the tab already names the state; only "All" shows it per row
            ...(current === "all" ? [{ key: "status", label: "Status", width: 110 }] : []),
            { key: "ceiling", label: "Ceiling", numeric: true, width: 120 },
            { key: "used", label: "Used", numeric: true, width: 150 },
            { key: "remaining", label: "Available", numeric: true, width: 120 },
            { key: "end", label: "Valid till", width: 115 },
            { key: "market", label: "Price vs market", width: 140, sort: false },
          ],
          rows: shown.map((contract) => ({
            key: contract.id,
            values: { ceiling: contract.value, used: contract.used, remaining: contract.remaining, end: contract.end_date,
              supplier: contract.vendor?.name },
            cells: {
              contract: `<button class="suite-record" type="button" data-row-open>${UI.tableText(contract.id, "suite-record-name")}</button>`,
              supplier: UI.tableText(contract.vendor?.name || contract.title || "—"),
              status: this.statusPill(contract.status),
              ceiling: UI.wholeMoney(contract.value),
              used: `${UI.wholeMoney(contract.used)} <span class="cell-muted">${this.usedPercent(contract)}</span>`,
              remaining: UI.wholeMoney(contract.remaining),
              end: `<span style="color:${contract.end_date < today ? "var(--color-danger-text)" :
                contract.end_date <= expiry ? "var(--color-warning-text)" : "inherit"}">${UI.date(contract.end_date)}</span>`,
              market: this.marketBadge(markets.get(contract.id)),
            },
          })),
          empty: "No contracts in this view",
        });
        table = UI.bindTable(wrap, {
          onOpen: (key, opener) => this.previewContract(rows.find((row) => row.id === key), opener, table, draw, drawSummary),
        });
        table.search(searchInput.value);
      };
      UI.bindFilterChips(chips, (key) => {
        current = key;
        Router.rememberFilters({ tab: key });
        draw();
        chips.querySelector('[aria-pressed="true"]')?.focus();
      });
      UI.bindSearch(searchInput, (query) => { Router.rememberFilters({ search: query || null }); table.search(query); });
      draw();
      if (this.may("price.view")) void this.eachMarket(comparisons, async (row) => {
        const evidence = await API.getJSON(`/api/contracts/${encodeURIComponent(row.id)}/market`).catch(() => null);
        if (!wrap.isConnected) return;
        markets.set(row.id, evidence);
        const cell = wrap.querySelector(`[data-row-key="${CSS.escape(row.id)}"] [data-column="market"]`);
        if (cell) cell.innerHTML = this.marketBadge(evidence);
      }, () => wrap.isConnected);
    } catch (error) {
      if (wrap.isConnected) wrap.innerHTML = error.status === 403
        ? UI.noAccess({ what: "rate contracts", error }) : UI.errorState({ title: "Contracts could not load" });
    }
  },

  async eachMarket(rows, run, active) {
    let next = 0;
    await Promise.all(Array.from({ length: Math.min(rows.length, 5) }, async () => {
      while (next < rows.length && active()) await run(rows[next++]);
    }));
  },

  /** "(74%)" of the ceiling used, as the server worked it out; empty when there is no ceiling. */
  usedPercent(contract) {
    return contract.pct_used == null ? "" : `(${formatQty(contract.pct_used)}%)`;
  },

  ceilingMeter(contract) {
    if (contract.used == null || !(Number(contract.value) > 0)) return UI.wholeMoney(contract.used);
    const used = DashKit.paise(contract.used);
    const ceiling = DashKit.paise(contract.value);
    if (used == null || ceiling == null || ceiling <= 0n) return UI.wholeMoney(contract.used);
    const pct = Number(used * 1000n / ceiling) / 10;
    return UI.meter({ value: pct, text: `${UI.wholeMoney(contract.used)} of ${UI.wholeMoney(contract.value)}`,
      tone: pct >= 100 ? "danger" : pct >= 80 ? "warning" : "success" });
  },

  marketBadge(evidence) {
    const best = (evidence?.prices || []).filter((row) => row.gap_pct != null)
      .sort((a, b) => Number(b.gap_pct) - Number(a.gap_pct))[0];
    if (!best) return UI.tableText("No data yet", "cell-muted");
    return UI.statusChip(best.above_thresholds ? `${contractPct(best.gap_pct)}% above` :
      Number(best.gap_pct) < 0 ? `${contractPct(String(best.gap_pct).replace("-", ""))}% below` :
        Number(best.gap_pct) === 0 ? "At market" : `${contractPct(best.gap_pct)}% above · within rule`,
    best.above_thresholds ? "blocked" : "done");
  },

  async mountMarketReview(host) {
    if (!host || !Auth.can("rfq.create", "contract.activate")) return;
    const reviews = await API.getJSON("/api/reviews").catch(() => []);
    if (!host.isConnected || !reviews.length) return;
    const review = reviews.find((row) => row.contract && (row.note?.summary || row.title));
    if (!review) return;
    host.hidden = false;
    host.innerHTML = UI.insight({
      recommendation: true,
      summary: review.note?.summary || review.title,
      details: `<a class="btn btn-sm" href="${this.href(review.contract)}">Review contract</a>`,
    });
  },

  async previewContract(contract, opener, table, redraw, refreshSummary) {
    const host = document.getElementById("contractPreview");
    if (!contract || !host || host.firstElementChild) return;
    const href = this.href(contract.id);
    table.select(contract.id);
    const base = { id: "contractListPanel", title: UI.documentInfo(contract.id) ? contract.vendor?.name || "Contract" : contract.title, number: UI.documentInfo(contract.id) ? contract.id : "",
      status: this.statusPill(contract.status), href };
    let changed = false;
    const panel = UI.openPreview(host, { ...base, body: UI.skeletonRows(3, "Loading contract") },
      { opener, onClose: () => {
        if (changed) {
          redraw?.();
          queueMicrotask(() => document.getElementById("tableWrap")?.querySelector("[data-row-open]")?.focus());
        } else table.select(null);
      } });
    const draw = async () => {
      try {
        const key = encodeURIComponent(contract.id);
        const [now, market] = await Promise.all([API.getContract(key), this.may("price.view")
          ? API.getJSON(`/api/contracts/${key}/market`).catch(() => null) : null]);
        if (!panel.isConnected) return;
        UI.refreshPanel(panel, {
          ...base, status: this.statusPill(now.status), amount: UI.wholeMoney(now.value),
          owner: this.owner(now), nextStep: this.nextStep(now), facets: this.contractFacets(now),
          items: this.priceItems(now) + this.priceComparison(market), itemsLabel: "Items and prices",
          insight: this.contractInsight(now, market), activity: this.activity(now),
          body: this.ordersSection(now) + this.panelLinks(now) + '<div id="contractPreviewAction" hidden></div>',
          footer: `<div id="contractDecision"></div>${now.can_manage
            ? '<button type="button" class="btn btn-sm" id="openContractPrice">Add price</button>' : ""}
            ${this.may("price.view") && this.may("rfq.create")
              ? '<button type="button" class="btn btn-sm" id="openContractReview">Review market prices</button>' : ""}`,
        });
        const refresh = async () => {
          if (!panel.isConnected) return;
          const latest = await draw();
          const row = opener?.closest("tr");
          if (!latest || !row?.isConnected) return;
          Object.assign(contract, latest);
          changed = true;
          const state = row.querySelector('[data-column="status"]');
          if (state) state.innerHTML = this.statusPill(latest.status);
          refreshSummary?.();
        };
        this.decision(panel.querySelector("#contractDecision"), now.id, now, refresh);
        panel.querySelector("#openContractPrice")?.addEventListener("click", () => {
          const target = panel.querySelector("#contractPreviewAction");
          target.hidden = false;
          this.priceList(target, now.id, now, refresh, true);
          target.querySelector("input")?.focus();
        });
        panel.querySelector("#openContractReview")?.addEventListener("click", () => {
          const target = panel.querySelector("#contractPreviewAction");
          target.hidden = false;
          this.marketPanel(target, now.id, market);
        });
        return now;
      } catch (error) {
        if (panel.isConnected) panel.querySelector(".suite-side-body").innerHTML = error.status === 403
          ? UI.noAccess({ what: "this contract", error }) : UI.errorState({ title: "Contract could not load" });
      }
    };
    await draw();
  },

  href(id) {
    return `#/contracts/${encodeURIComponent(id)}`;
  },

  owner(contract) {
    return contract.owner_name || (contract.version_waiting ? "Contract approver" : "Buyer");
  },

  nextStep(contract) {
    if (contract.version_waiting) return `Review price version ${contract.draft_version}`;
    if (contract.status === "draft") return contract.source_rfq && !contract.supplier_accepted_at
      ? "Get supplier acceptance" : "Review for activation";
    return contract.status === "active" ? "Use active prices" : "Review contract term";
  },

  contractFacets(contract) {
    return [
      ["Ceiling", UI.wholeMoney(contract.value)], ["Used", `${UI.wholeMoney(contract.used)} ${this.usedPercent(contract)}`.trim()],
      ["Remaining", UI.wholeMoney(contract.remaining)], ["Valid", `${UI.date(contract.start_date)} to ${UI.date(contract.end_date)}`],
      ["Supplier", this.esc(contract.vendor?.name)],
    ];
  },

  /** The purchase orders placed against this contract (the server lists them). */
  ordersSection(contract) {
    const orders = contract.orders || [];
    return UI.formSection(`Purchase orders (${orders.length})`, orders.length ? `<ul class="u-plain-list sup-list">${orders.slice(0, 6).map((order) =>
      `<li>${UI.documentNumber(order.id, { href: `#/purchase-orders/${encodeURIComponent(order.id)}` })}
        <span class="cell-muted">${this.esc(Terms.plain(order.status))} · ${UI.wholeMoney(order.amount)}</span></li>`).join("")}</ul>`
      : UI.recordEmpty("No orders against this contract yet."));
  },

  /** Where the supplier answers: its own portal, opened for this company and supplier. */
  portalHref(contract) {
    const company = typeof Auth !== "undefined" && Auth.me?.tenant;
    return contract.vendor?.id && company
      ? `/portal.html?${new URLSearchParams({ company, supplier: contract.vendor.id })}` : "";
  },

  panelLinks(contract) {
    const portal = this.portalHref(contract);
    return `<div class="sup-links"><a class="sup-full-link" href="${this.href(contract.id)}">Open full page</a>${portal
      ? ` <a class="sup-full-link" href="${this.esc(portal)}" target="_blank" rel="noopener">Open in supplier portal</a>` : ""}</div>`;
  },

  activity(contract) {
    return [
      ...(contract.supplier_accepted_at ? [{ title: "Supplier accepted", detail: contract.supplier_accepted_by, date: contract.supplier_accepted_at }] : []),
      ...(contract.supplier_declined_at ? [{ title: "Supplier declined", detail: contract.decline_reason, date: contract.supplier_declined_at }] : []),
      ...(contract.version_waiting ? [{ title: `Price version ${contract.draft_version} submitted` }] : []),
    ];
  },

  contractInsight(contract, market) {
    const flagged = (market?.prices || []).filter((price) => price.above_thresholds);
    const refusal = UI.displayText(contract.activation_refused || "");
    const marketSummary = flagged.length ? `${plural(flagged.length, "contract price")} above market. Review before buying.` : "";
    const evidence = flagged.map((price) => `<li>${this.esc(price.latest_benchmark?.item_name || "Item")} · ${UI.money(price.gap_inr, true)}
      per unit above market · ${this.esc(UI.ruleWords(price.rule))} · ${this.esc(price.latest_benchmark?.source_name)}
      ${price.latest_benchmark?.effective_date ? UI.date(price.latest_benchmark.effective_date) : ""}</li>`).join("");
    return UI.insight({
      recommendation: Boolean(marketSummary),
      summary: [refusal, marketSummary].filter(Boolean).join(" · "),
      details: evidence ? `<ul class="u-list">${evidence}</ul>` : "",
    });
  },

  priceItems(contract) {
    const prices = contract.prices || [];
    return prices.length ? `<ul class="u-plain-list u-stack-sm">${prices.map((price) =>
      `<li><details class="more"><summary>${this.esc(price.name || "Item")} · ${UI.wholeMoney(price.price)} / ${this.esc(UI.unit(price.uom))}</summary>
        ${UI.facts([
          ["Price basis", `Contract price · Version ${this.esc(price.version)}`],
          ["Minimum quantity", this.esc(formatQty(price.min_qty))],
          ["Lead time", price.lead_days == null ? "" : this.esc(plural(price.lead_days, "day"))],
          ["Applies at", this.esc(price.where)], ["Valid from", UI.date(price.valid_from)], ["Valid to", UI.date(price.valid_to)],
        ])}</details></li>`).join("")}</ul>` : UI.recordEmpty("No prices recorded.");
  },

  priceComparison(market) {
    const rows = (market?.prices || []).filter((row) => row.market != null);
    return UI.formSection("Contract and market rates", rows.length ? UI.dataTable({
      label: "Contract and market rates", columns: [
        { key: "item", label: "Item", sort: false }, { key: "rate", label: "Contract rate", numeric: true, sort: false },
        { key: "market", label: "Market", numeric: true, sort: false },
      ], rows: rows.map((row) => ({ key: row.price_record, cells: {
        item: UI.tableText(row.latest_benchmark?.item_name || row.item_code),
        rate: `${UI.wholeMoney(row.contract_price)} / ${this.esc(UI.unit(row.uom))}`,
        market: `${UI.wholeMoney(row.market)} / ${this.esc(UI.unit(row.uom))}`,
      } })),
    }) : UI.recordEmpty("No data yet"));
  },

  async marketComparisons(host, benchmarks) {
    const selections = [...new Map(benchmarks.map((row) => [row.item_code, row])).values()];
    const rows = [];
    host.innerHTML = UI.loadingState(2, "Loading market comparisons");
    await this.eachMarket(selections, async (benchmark) => {
      const data = await API.getJSON(`/api/items/${encodeURIComponent(benchmark.item_code)}/prices`).catch(() => null);
      if (!data) return;
      const comparable = (data.contract_prices || []).find((contract) => contract.market_gap?.market != null);
      rows.push({ item: data.item, last: data.last_paid, comparable });
    }, () => host.isConnected);
    if (!host.isConnected) return;
    rows.sort((a, b) => a.item.name.localeCompare(b.item.name));
    host.innerHTML = UI.card({ title: "Our prices against the market", sub: "Gap uses comparable contract and market rates",
      body: UI.dataTable({ label: "Our prices against the market", empty: "No data yet",
        columns: [{ key: "item", label: "Item", sort: false }, { key: "last", label: "Last paid", numeric: true, sort: false },
          { key: "contract", label: "Contract", numeric: true, sort: false }, { key: "market", label: "Market", numeric: true, sort: false },
          { key: "gap", label: "Gap", sort: false }],
        rows: rows.map(({ item, last, comparable }) => ({ key: item.code, cells: {
          item: UI.tableText(item.name) + UI.tableText(item.code, "cell-muted doc-no"),
          last: last?.price == null ? "—" : UI.wholeMoney(last.price),
          contract: comparable ? UI.wholeMoney(comparable.price) : "—",
          market: comparable ? UI.wholeMoney(comparable.market_gap.market) : "—",
          gap: comparable ? this.marketBadge({ prices: [comparable.market_gap] }) : "—",
        } })),
      }) });
  },

  marketHref(benchmark) {
    return `#/contracts?tab=market${benchmark == null ? "" : `&benchmark=${encodeURIComponent(benchmark)}`}`;
  },

  async renderMarket(container, benchmark) {
    container.innerHTML = `<div class="page-header page-header-row">${benchmark ? "" : "<h1>Market prices</h1>"}<div class="page-actions" id="marketActions"></div></div>
      <div id="marketWrap">${UI.skeletonRows(4, "Loading market prices")}</div>`;
    await this.market(container.querySelector("#marketWrap"), { benchmark });
  },

  async onboarding(box) {
    if (!box) return;
    if (this.forming) { this.forming = false; box.innerHTML = ""; return; }
    this.forming = true;
    box.innerHTML = UI.loadingState(3, "Loading suppliers and payment terms.");
    const [suppliers, terms] = await Promise.allSettled([API.listVendors(), API.getJSON("/api/payment-terms")]);
    if (!document.body.contains(box) || !this.forming) return;
    const active = suppliers.status === "fulfilled" ? suppliers.value.filter((supplier) => supplier.active) : [];
    const paymentTerms = terms.status === "fulfilled" ? terms.value : [];
    box.innerHTML = UI.card({
      title: "Store a Contract",
      body: `<form id="contractCreateForm" class="form-grid">
        <div class="req-picker"><label>Supplier<input id="contractSupplierPick" autocomplete="off" required></label>
          <ul class="req-picker-options" hidden></ul></div>
        <label>Contract type<select name="type"><option value="rate_contract">Rate contract</option><option value="framework">Framework agreement</option><option value="service_contract">Service contract</option></select></label>
        ${UI.filterDateField({ label: "Valid from", name: "valid_from" })}
        ${UI.filterDateField({ label: "Valid to", name: "valid_to" })}
        <label>Ceiling before tax<input type="number" min="0" step="any" name="max_value" placeholder="Optional"></label>
        <label>Payment terms<select name="payment_terms_code"><option value="">—</option>${paymentTerms.map((term) => `<option value="${this.esc(term.code)}">${this.esc(term.name)}</option>`).join("")}</select></label>
        <label>Delivery terms<input name="delivery_terms"></label>
        <label>Freight terms<input name="freight_terms"></label>
        <label>Warranty (months)<input type="number" min="0" name="warranty_months"></label>
        <label>Service levels<textarea name="sla_text" rows="3"></textarea></label>
        ${UI.formActions({ primary: '<button type="submit" class="btn btn-primary" id="saveContract">Store contract</button>', secondary: '<button type="button" class="btn" id="cancelContract">Cancel</button>' })}
        <span id="contractCreateNote" class="field-error" role="alert"></span>
      </form>`,
    });
    if (!active.length) box.querySelector("#contractCreateForm").insertAdjacentHTML("afterbegin", UI.callout("warning", "No active supplier is available", "Activate a supplier before storing a contract with it."));
    box.querySelector("#cancelContract").addEventListener("click", () => { this.forming = false; box.innerHTML = ""; });
    const create = box.querySelector("#contractCreateForm");
    this.prepareDateFields(create, ["valid_to"]);
    const input = create.querySelector("#contractSupplierPick");
    const suppliersByLabel = new Map(active.map((supplier) => [`${supplier.name} (${supplier.id})`, supplier.id]));
    UI.bindTypeAhead(input, create.querySelector(".req-picker-options"), () =>
      [...suppliersByLabel.keys()].map((label) => ({ label })));
    create.addEventListener("submit", (event) => {
      event.preventDefault();
      const fields = this.readForm(create);
      if (!fields) return;
      this.run(box.querySelector("#saveContract"), box.querySelector("#contractCreateNote"), async () => {
        const supplier = suppliersByLabel.get(input.value);
        UI.fieldError(input, supplier ? "" : "Choose a supplier from the list.");
        if (!supplier) { input.focus(); return; }
        const data = await this.post("/api/contracts", { ...fields, supplier_code: supplier }, "The contract was not stored.");
        this.forming = false;
        UI.actionToast({ number: data.id, outcome: "saved as draft", next: { message: "Add item prices" }, href: this.href(data.id) });
        window.location.hash = this.href(data.id);
      });
    });
  },

  /** Market prices: the benchmarks on file, and (for a person who enters them) a form and an upload, folded away. */
  async market(wrap, { benchmark, report } = {}) {
    if (!wrap) return;
    if (!this.may("price.view")) {
      wrap.innerHTML = UI.callout("info", "Read only", "Only a person with market price access can see these prices. Market evidence never changes a contract price.");
      return;
    }
    let data;
    try { data = await API.getJSON("/api/benchmarks"); }
    catch { if (document.body.contains(wrap)) wrap.innerHTML = UI.errorState({ title: "Market prices could not load", text: "Reload the page to try again." }); return; }
    if (!wrap.isConnected) return;
    const actions = wrap.parentElement.querySelector("#marketActions");
    if (benchmark) {
      actions.innerHTML = UI.backLink(this.marketHref(), "Market prices");
      const record = data.benchmarks.find((row) => String(row.id) === String(benchmark));
      if (record) this.marketRecord(wrap, record, data.can_verify);
      else wrap.innerHTML = UI.errorState({ title: "Benchmark could not be found" });
      return;
    }
    actions.innerHTML = data.can_enter ? '<button type="button" class="btn btn-primary" id="openBenchmarkEntry">Add benchmark</button><button type="button" class="btn" id="openBenchmarkUpload">Upload benchmarks</button>' : "";
    const e = this.esc;

    const columns = [
      { key: "item", label: "Item" }, { key: "price", label: "Price", numeric: true, width: 120 },
      { key: "date", label: "Effective date", width: 115 }, { key: "region", label: "Region", width: 145 },
      { key: "source", label: "Source", width: 145 }, { key: "status", label: "Status", width: 125 },
    ];
    const rows = data.benchmarks.map((benchmark) => ({
      key: benchmark.id, values: { price: benchmark.price, date: benchmark.effective_date },
      cells: {
        item: UI.recordButton(benchmark.item_name || "Item"),
        price: `${UI.money(benchmark.price, true)} <span class="cell-muted">${e(UI.unit(benchmark.uom))}</span>`,
        date: UI.date(benchmark.effective_date),
        region: UI.tableText(benchmark.region_name),
        source: UI.tableText(benchmark.source_name),
        status: this.benchmarkStatus(benchmark),
      },
    }));
    const entry = data.can_enter ? `<details class="more" id="benchmarkEntry"${data.benchmarks.length ? "" : " open"}><summary>Add or upload benchmarks</summary>
      ${UI.card({ title: "Add a Benchmark", body: data.can_enter ? `<form id="benchmarkAddForm" class="form-grid">
        ${this.benchmarkFields()}
        ${UI.formActions({ primary: '<button type="submit" class="btn btn-primary" id="addBenchmark">Add benchmark</button>' })}<span id="benchmarkNote" class="field-error" role="alert"></span>
      </form>` : `<p class="cell-muted">Read only.</p>` })}
      ${UI.card({ title: "Upload a Sheet", body: data.can_enter ? `<div class="btn-row"><button type="button" class="btn" id="benchmarkTemplate">Download template</button><label class="btn">Choose sheet<input type="file" id="benchmarkFile" accept=".csv,.xlsx" hidden></label><button type="button" class="btn" id="benchmarkUpload">Upload</button></div><div id="benchmarkUploadResult" class="u-mt-2" role="status"></div>` : `<p class="cell-muted">Read only.</p>` })}
    </details>` : "";
    const query = wrap.querySelector("#marketSearch")?.value || Router.context?.params.search || "";
    const latest = new Map();
    for (const benchmark of data.benchmarks.filter((row) => row.counts).sort((a, b) => b.effective_date.localeCompare(a.effective_date))) {
      const key = JSON.stringify([benchmark.item_code, benchmark.region, benchmark.uom]);
      if (!latest.has(key)) latest.set(key, benchmark);
    }
    const periods = [["all", "All dates"], ["1", "1 month"], ["6", "6 months"], ["12", "12 months"]];
    let period = wrap.dataset.benchmarkPeriod || Router.context?.params.benchmarkPeriod || "all";
    if (!periods.some(([key]) => key === period)) period = "all";
    const cards = [...latest.values()].slice(0, 3).map((row) => ({
      label: row.item_name || "Benchmark", value: UI.wholeMoney(row.price),
      sub: [UI.unit(row.uom) && `per ${UI.unit(row.uom)}`, row.region_name, row.source_name, UI.date(row.effective_date)].filter(Boolean).join(" · "),
      href: this.marketHref(row.id),
    }));
    wrap.innerHTML = `<div data-benchmark-charts class="suite-kpi-row u-mb-3"></div>
      <div id="marketComparison" class="u-mb-3"></div>${entry}
      ${report ? UI.card({ title: "Upload result", body: this.uploadReportHtml(report), actions: '<button type="button" class="btn btn-sm" id="dismissBenchmarkReport">Dismiss</button>' }) : ""}
      <div class="buying-list-tools"><div id="marketPeriods">${UI.filterChips({ label: "Effective date", items:
        periods.map(([key, label]) => ({ key, label, active: period === key })) })}</div>
        <div class="table-toolbar"><label class="table-search"><span class="sr-only">Search market prices</span>
          <input id="marketSearch" type="search" placeholder="Search market prices" value="${e(query)}"></label></div>
      </div>
      <div class="buying-workspace"><div id="benchmarkTable"></div>
        <aside id="marketReview" hidden></aside></div>
      <div id="benchmarkPreview"></div>`;
    void this.mountMarketReview(wrap.querySelector("#marketReview"));
    wrap.querySelector("#dismissBenchmarkReport")?.addEventListener("click", (event) => event.currentTarget.closest("section, .card")?.remove());
    const revealEntry = (target) => {
      const entry = wrap.querySelector("#benchmarkEntry");
      entry.open = true;
      wrap.querySelector(target)?.focus();
    };
    const addAction = actions.querySelector("#openBenchmarkEntry");
    const uploadAction = actions.querySelector("#openBenchmarkUpload");
    if (addAction) addAction.onclick = () => revealEntry("#benchmarkAddForm input");
    if (uploadAction) uploadAction.onclick = () => revealEntry("#benchmarkTemplate");
    const search = wrap.querySelector("#marketSearch");
    const list = wrap.querySelector("#benchmarkTable");
    let table;
    const draw = () => {
      let shown = rows;
      if (period !== "all") {
        const asOf = data.on || businessToday();
        const [year, month, day] = asOf.split("-").map(Number);
        const startMonth = new Date(Date.UTC(year, month - 1 - Number(period), 1));
        const lastDay = new Date(Date.UTC(startMonth.getUTCFullYear(), startMonth.getUTCMonth() + 1, 0)).getUTCDate();
        startMonth.setUTCDate(Math.min(day, lastDay));
        const start = startMonth.toISOString().slice(0, 10);
        shown = rows.filter((row) => row.values.date >= start && row.values.date <= asOf);
      }
      const visibleIds = new Set(shown.map((row) => row.key));
      const chartHost = wrap.querySelector("[data-benchmark-charts]");
      chartHost.innerHTML = cards.length ? [...latest.values()].slice(0, 3).map((current, index) => {
        const trend = data.benchmarks.filter((row) => visibleIds.has(row.id) && row.status === "verified"
          && row.effective_date <= current.effective_date && row.item_code === current.item_code && row.uom === current.uom
          && row.region === current.region && row.basis === current.basis && row.source_name === current.source_name)
          .sort((a, b) => a.effective_date.localeCompare(b.effective_date));
        const start = new Date(current.effective_date + "T00:00:00Z");
        start.setUTCDate(start.getUTCDate() - 30);
        const earlier = trend.findLast((row) => row.effective_date <= start.toISOString().slice(0, 10));
        const change = earlier ? ReportsView.spendChange(DashKit.paise(current.price), DashKit.paise(earlier.price)) : "";
        return UI.card({ title: cards[index].label, sub: cards[index].sub,
          actions: `<a href="${cards[index].href}" class="btn btn-sm">${UI.wholeMoney(current.price)}</a>`,
          body: Charts.spark({ title: cards[index].label + " verified benchmark history", points: trend.map((row) =>
            ({ label: UI.date(row.effective_date), value: row.price })), format: (value) => UI.wholeMoney(value) }) +
            (change ? UI.statusChip(`${change} since ${UI.date(earlier.effective_date)}`, "info") : "") });
      }).join("") : UI.recordEmpty("No data yet");
      list.innerHTML = UI.dataTable({ label: "Market prices", columns, rows: shown, open: true, empty: "No market prices in this period" });
      table = UI.bindTable(list, { onOpen: (key, opener) => {
        const benchmark = data.benchmarks.find((row) => String(row.id) === key);
        this.previewBenchmark(wrap, benchmark, data.can_verify, opener, table);
      } });
      table.search(search.value);
    };
    UI.bindFilterChips(wrap.querySelector("#marketPeriods"), (key) => {
      period = wrap.dataset.benchmarkPeriod = key;
      Router.rememberFilters({ benchmarkPeriod: key === "all" ? null : key });
      draw();
    });
    UI.bindSearch(search, (words) => {
      Router.rememberFilters({ search: words || null });
      table.search(words);
    });
    draw();
    void this.marketComparisons(wrap.querySelector("#marketComparison"), [...latest.values()]);
    const add = wrap.querySelector("#benchmarkAddForm");
    this.prepareDateFields(add);
    if (add) { this.wireItemPicker(add); this.benchmarkRegions(add); }
    if (add) add.addEventListener("submit", (event) => {
      event.preventDefault();
      const fields = this.readForm(add);
      if (!fields) return;
      this.run(wrap.querySelector("#addBenchmark"), wrap.querySelector("#benchmarkNote"), async () => {
        const result = await this.post("/api/benchmarks", fields, "The benchmark was not added.");
        UI.actionToast({ outcome: "Benchmark added", next: { message: "Waiting for independent verification" }, href: this.marketHref(result.id) });
        await this.market(wrap);
      });
    });
    const template = wrap.querySelector("#benchmarkTemplate");
    if (template) template.addEventListener("click", () => this.run(template, wrap.querySelector("#benchmarkUploadResult"), async () => {
      const response = await Auth.fetch(`${API.base}/api/benchmarks/template`);
      if (!response.ok) throw new Error("The template could not be downloaded. Reload the page to try again.");
      const url = URL.createObjectURL(await response.blob());
      const anchor = document.createElement("a"); anchor.href = url; anchor.download = "market_benchmark.csv"; anchor.click();
      setTimeout(() => URL.revokeObjectURL(url), 10000);
    }));
    const upload = wrap.querySelector("#benchmarkUpload");
    if (upload) upload.addEventListener("click", () => {
      const out = wrap.querySelector("#benchmarkUploadResult");
      const file = wrap.querySelector("#benchmarkFile");
      if (!file.files.length) { out.textContent = "Choose a CSV or Excel sheet first."; return; }
      this.run(upload, out, async () => {
        out.textContent = "";
        const form = new FormData(); form.append("file", file.files[0]);
        const result = await API.upload("/api/benchmarks/upload", form, {
          inputs: [file], buttons: [upload], href: this.marketHref(),
          success: (data) => `loaded: ${plural(data.loaded, "benchmark")} · ${plural(data.rejected?.length || 0, "row")} refused · ${data.loaded ? "Waiting for independent verification" : "Review upload results"}`,
          problem: (data) => !data.loaded && !data.skipped && !data.changed?.length ? data.rejected?.[0]?.reason : "",
        });
        if (!result.ok) {
          out.innerHTML = UI.callout("danger", "Upload failed", e(this.detailText(result.data, "The sheet was not loaded.")));
          return;
        }
        await this.market(wrap, { report: result.data });
      });
    });
  },

  benchmarkFields(benchmark = {}) {
    const e = this.esc;
    const option = (value, current, label) => `<option value="${e(value)}"${value === current ? " selected" : ""}>${e(label)}</option>`;
    const kinds = [["index", "Index"], ["price_list", "Price list"], ["market_survey", "Market survey"], ["other", "Other"]];
    return `${benchmark.id ? "" : this.itemPicker()}
      <label>Price before GST<input name="price" type="number" min="0" step="any" required value="${e(benchmark.price)}"></label>
      <label>Unit<input name="uom" required value="${e(benchmark.uom)}"></label>
      <label>Basis<select name="basis">${Object.entries(this.BASIS_WORDS).map(([value, label]) => option(value, benchmark.basis, label)).join("")}</select></label>
      ${UI.filterDateField({ label: "Effective date", name: "effective_date", value: benchmark.effective_date })}
      <label>Region<select name="region_code"><option value="">National</option>${benchmark.region
        ? option(benchmark.region, benchmark.region, benchmark.region_name) : ""}</select></label>
      <label>Source type<select name="source_kind">${kinds.map(([value, label]) => option(value, benchmark.source_kind, label)).join("")}</select></label>
      <label>Source name<input name="source_name" required value="${e(benchmark.source_name)}"></label>
      <label>Source reference<input name="source_ref" value="${e(benchmark.source_ref)}"></label>
      <label>Note<input name="note" value="${e(benchmark.note)}"></label>`;
  },

  async benchmarkRegions(form) {
    const region = form.elements.region_code;
    try {
      const regions = await API.getJSON("/api/regions");
      if (!region.isConnected) return;
      const current = region.value;
      const available = new Map([...region.options].map(({ value, textContent }) => [value, textContent]));
      for (const entry of regions) available.set(entry.code, entry.name);
      region.replaceChildren(...Array.from(available, ([value, name]) => new Option(name, value, false, value === current)));
    } catch {
      if (region.isConnected) UI.fieldError(region, "Regions could not load.");
    }
  },

  benchmarkStatus(benchmark) {
    const tones = { verified: "approved", unverified: "waiting", rejected: "rejected" };
    return UI.statusChip(this.BENCHMARK_WORDS[benchmark.status] || "Recorded", tones[benchmark.status]);
  },

  benchmarkOptions(benchmark, canVerify) {
    const pending = benchmark.status === "unverified";
    const canReview = benchmark.can_verify ?? (canVerify && pending);
    return {
      title: benchmark.item_name || "Market benchmark", status: this.benchmarkStatus(benchmark),
      amount: `${UI.money(benchmark.price, true)} / ${UI.unit(benchmark.uom)}`,
      owner: pending ? "Benchmark verifier" : "Price review",
      nextStep: pending ? "Independent verification" : benchmark.counts ? "Available for price comparisons" : "Review price evidence",
      facets: [
        ["Effective date", UI.date(benchmark.effective_date)], ["Region", this.esc(benchmark.region_name)],
        ["Source", this.esc(benchmark.source_name)],
      ],
      items: UI.facts([
        ["Item", this.esc(benchmark.item_name || "Item")], ["Basis", this.esc(this.BASIS_WORDS[benchmark.basis])],
        ["Reference", this.esc(benchmark.source_ref)], ["Age", this.esc(plural(benchmark.age_days, "day"))],
      ]),
      insight: UI.insight({ summary: benchmark.counts ? "This benchmark counts in price comparisons."
        : UI.displayText(benchmark.why || benchmark.rejected_reason || "Waiting for price review."),
        details: UI.facts([["Source", this.esc(benchmark.source_name)], ["Price", UI.money(benchmark.price, true)],
          ["Effective date", UI.date(benchmark.effective_date)], ["Note", this.esc(benchmark.note)]]) }),
      activity: [
        { title: "Benchmark entered", date: benchmark.entered_at, detail: UI.person(benchmark.entered_by, null, "Price team") },
        ...(pending ? [] : [{ title: this.BENCHMARK_WORDS[benchmark.status], date: benchmark.verified_at,
          detail: benchmark.rejected_reason || UI.person(benchmark.verified_by, null, "Benchmark verifier") }]),
      ],
      footer: `${canReview ? `<div class="btn-row">
        <button type="button" class="btn btn-primary" id="verifyBenchmark">Verify benchmark</button>
        <button type="button" class="btn" id="benchmarkReject">Reject benchmark</button>
      </div>` : ""}${benchmark.can_edit ? '<button type="button" class="btn" id="editBenchmark">Edit benchmark</button>' : ""}`,
      body: `${canReview ? `<div id="benchmarkReasonArea" hidden>
        <label class="field">Rejection reason<input id="benchmarkReason" required></label>
        ${UI.formActions({ primary: '<button type="button" class="btn btn-danger" id="benchmarkRejectSend">Confirm rejection</button>' })}
      </div><span class="field-error" role="alert" id="benchmarkActionNote"></span>` : ""}
        ${benchmark.can_edit ? `<form id="benchmarkEditForm" hidden><div class="form-grid">${this.benchmarkFields(benchmark)}</div>
          ${UI.formActions({ primary: '<button type="submit" class="btn btn-primary" id="saveBenchmark">Save benchmark</button>' })}
          <span id="benchmarkEditNote" class="field-error" role="alert"></span></form>` : ""}`,
    };
  },

  previewBenchmark(wrap, benchmark, canVerify, opener, table) {
    const host = wrap.querySelector("#benchmarkPreview");
    if (!benchmark || host.firstElementChild) return;
    const key = String(benchmark.id);
    const options = (record) => {
      const detail = this.benchmarkOptions(record, canVerify);
      return { ...detail, id: "benchmarkPanel", href: this.marketHref(key),
        body: detail.body + '<details class="more"><summary>Compare price sources</summary><div id="benchmarkPriceView"></div></details>' };
    };
    table.select(key);
    const panel = UI.openPreview(host, options(benchmark), { opener, onClose: () => table.select(null) });
    const update = async () => {
      const { benchmarks } = await API.getJSON("/api/benchmarks");
      const fresh = benchmarks.find((row) => String(row.id) === key);
      if (!panel.isConnected || !fresh) return;
      Object.assign(benchmark, fresh);
      UI.refreshPanel(panel, options(fresh));
      this.wireBenchmark(panel, benchmark, update);
      const row = opener?.closest("tr");
      if (!row) return;
      const fields = {
        status: this.benchmarkStatus(fresh),
        price: `${UI.money(fresh.price, true)} <span class="cell-muted">${this.esc(UI.unit(fresh.uom))}</span>`,
        date: UI.date(fresh.effective_date), source: UI.tableText(fresh.source_name), region: UI.tableText(fresh.region_name),
      };
      for (const [key, value] of Object.entries(fields)) row.querySelector(`[data-column="${key}"]`).innerHTML = value;
      row.querySelector('[data-column="price"]').dataset.value = fresh.price;
      row.querySelector('[data-column="date"]').dataset.value = fresh.effective_date;
    };
    this.wireBenchmark(panel, benchmark, update);
  },

  marketRecord(wrap, benchmark, canVerify) {
    const { items, insight, activity, footer, body, ...header } = this.benchmarkOptions(benchmark, canVerify);
    wrap.innerHTML = `${UI.objectHeader({ ...header, actions: footer })}
      <div class="doc-layout">
        <div class="doc-main">${UI.card({ title: "Price evidence", body: items + body })}
          <details class="more"><summary>Compare price sources</summary><div id="benchmarkPriceView"></div></details></div>
        <aside class="doc-side">${insight}${UI.card({ title: "History", body: UI.historyTable(activity) })}</aside>
      </div>`;
    this.wireBenchmark(wrap, benchmark, () => this.market(wrap, { benchmark: benchmark.id }));
  },

  wireBenchmark(root, benchmark, refresh) {
    const prices = root.querySelector("#benchmarkPriceView");
    prices?.closest("details").addEventListener("toggle", (event) => {
      if (event.currentTarget.open && !prices.hasChildNodes()) PriceView.open(prices, benchmark.item_code);
    });
    const verify = root.querySelector("#verifyBenchmark");
    const reject = root.querySelector("#benchmarkReject");
    const edit = root.querySelector("#editBenchmark");
    const form = root.querySelector("#benchmarkEditForm");
    if (edit && form) {
      edit.onclick = () => {
        form.hidden = false;
        form.elements.price.focus();
      };
      this.benchmarkRegions(form);
      form.onsubmit = (event) => {
        event.preventDefault();
        const fields = this.readForm(form);
        if (!fields) return;
        this.run(form.querySelector("#saveBenchmark"), form.querySelector("#benchmarkEditNote"), async () => {
          const result = await API.putJSON(`/api/benchmarks/${encodeURIComponent(benchmark.id)}`, fields);
          if (!result.ok) throw new Error(this.detailText(result.data, "Benchmark could not be saved."));
          UI.actionToast({ outcome: "Benchmark updated", detail: benchmark.item_name,
            next: { message: "Waiting for independent verification" }, href: this.marketHref(benchmark.id) });
          await refresh();
        });
      };
    }
    if (!verify || !reject) return;
    const reason = root.querySelector("#benchmarkReason");
    const area = root.querySelector("#benchmarkReasonArea");
    const confirm = root.querySelector("#benchmarkRejectSend");
    const note = root.querySelector("#benchmarkActionNote");
    const action = (button, verb, body) => this.run(button, note, async () => {
      await this.post(`/api/benchmarks/${encodeURIComponent(benchmark.id)}/${verb}`, body, "Benchmark could not be updated.");
      UI.actionToast({ outcome: verb === "verify" ? "Benchmark verified" : "Benchmark rejected", detail: benchmark.item_name,
        next: { message: verb === "verify" ? "Available for eligible price comparisons" : "Decision saved to market prices" },
        href: this.marketHref(benchmark.id) });
      await refresh();
    });
    verify.onclick = () => action(verify, "verify", { note: "" });
    reject.onclick = () => { area.hidden = false; reason.focus(); };
    confirm.onclick = () => {
      const value = reason.value.trim();
      UI.fieldError(reason, value ? "" : "Enter a reason.");
      if (!value) { reason.focus(); return; }
      action(confirm, "reject", { reason: value });
    };
  },

  /**
   * The contract page: the decision (when there is one) above four tabs: how much of the ceiling is used with its term
   * and agreed terms; the prices with the market evidence behind them; the price versions; the orders placed on it.
   */
  async detail(container, id, refreshing = false) {
    const navigation = Router.turn;
    const head = (title) => `<div class="page-header page-header-row"><div>${this.backLink()}<h1>${title}</h1></div></div>`;
    if (!refreshing) container.innerHTML = `${head(UI.documentNumber(id))}<div class="card"><div class="card-body">${UI.loadingState(5, "Loading this contract.")}</div></div>`;
    let contract;
    try { contract = await API.getContract(encodeURIComponent(id)); }
    catch (error) {
      if (document.body.contains(container) && error && error.status === 403) { container.innerHTML = `${head(`Contract ${this.esc(id)}`)}${UI.noAccess({ what: "this contract", error })}`; return; }
      if (document.body.contains(container)) container.innerHTML = `${head(`Contract ${this.esc(id)}`)}${UI.errorState({ title: "This contract could not load", text: "It may not be in the contract master, or the code in the address is not right.", action: '<a class="btn" href="#/contracts">Back to contracts</a>' })}`;
      return;
    }
    if (!container.isConnected) return;
    if (navigation !== Router.turn) return;
    if (contract.error) {
      container.innerHTML = `${head(`Contract ${this.esc(id)}`)}${UI.errorState({ title: "This contract could not load", text: contract.error, action: '<a class="btn" href="#/contracts">Back to contracts</a>' })}`;
      return;
    }
    const activity = this.activity(contract);
    const turn = Router.turn;
    const refresh = () => {
      if (container.isConnected && turn === Router.turn) return this.detail(container, id, true);
    };
    container.innerHTML = `
      ${this.backLink()}
      ${UI.objectHeader({
        title: UI.documentInfo(id) ? contract.vendor?.name || "Contract" : contract.title, number: UI.documentInfo(id) ? id : "", status: this.statusPill(contract.status),
        owner: this.owner(contract), nextStep: this.nextStep(contract), amount: UI.money(contract.value, true),
        facets: this.contractFacets(contract),
        actions: '<div id="contractDecision"></div>' + (contract.can_manage ? '<button type="button" class="btn" id="openContractPrice">Add price</button>' : ""),
      })}
      <div class="doc-layout">
        <div class="doc-main">
          <div id="contractPrices"></div>
          <details class="more"><summary>Price versions</summary><div id="contractVersions"></div></details>
          <details class="more"><summary>Market evidence</summary><div id="contractMarket">${UI.loadingState(3, "Loading market evidence.")}</div></details>
        </div>
        <aside class="doc-side">
          <div id="contractInsight">${this.contractInsight(contract)}</div>
          ${UI.card({ title: "History", body: activity.length ? UI.historyTable(activity) : UI.recordEmpty("No activity recorded.") })}
          <div id="contractUsage"></div>
          <div id="contractOrders"></div>
          <details class="more"><summary>Contract terms</summary><div id="contractTerm"></div></details>
        </aside>
      </div>`;
    this.decision(container.querySelector("#contractDecision"), id, contract, refresh);
    this.usage(container.querySelector("#contractUsage"), contract);
    this.term(container.querySelector("#contractTerm"), contract);
    this.priceList(container.querySelector("#contractPrices"), id, contract, refresh);
    container.querySelector("#openContractPrice")?.addEventListener("click", () => {
      const form = container.querySelector("#contractPriceForm");
      if (!form) return;
      form.closest("details").open = true;
      form.querySelector("input")?.focus();
    });
    this.versions(container.querySelector("#contractVersions"), contract);
    this.orderHistory(container.querySelector("#contractOrders"), contract);
    if (refreshing) WorkRecommendations.attachPage(container, "contracts", id, {});
    this.marketPanel(container.querySelector("#contractMarket"), id).then((market) => {
      const insight = container.querySelector("#contractInsight");
      if (insight && turn === Router.turn) insight.innerHTML = this.contractInsight(contract, market);
    });
  },

  /**
   * The versions the API already returns with each price row, told in order. There is no separate versions route: a
   * version's state is read from its rows (draft, in force or past), never worked out as a price or a decision.
   */
  versions(box, contract) {
    if (!box) return;
    const prices = contract.prices || [];
    if (!prices.length) {
      box.innerHTML = UI.emptyState({ title: "No price versions yet", text: "Add a price on the Prices tab; a draft becomes its own version.", icon: "ti-history", compact: true });
      return;
    }
    const groups = new Map();
    prices.forEach((price) => {
      const key = price.version === null || price.version === undefined ? "?" : String(price.version);
      if (!groups.has(key)) groups.set(key, []);
      groups.get(key).push(price);
    });
    const rows = [...groups.entries()]
      .sort((a, b) => (Number(b[0]) || 0) - (Number(a[0]) || 0))
      .map(([version, lines]) => {
        const draft = lines.some((line) => line.status === "draft");
        const active = lines.some((line) => line.status === "active");
        const state = draft ? (contract.version_waiting ? UI.pill("Waiting for activation", "waiting") : UI.pill("Draft", "draft")) : active ? UI.pill("In force", "done") : UI.pill("Past", "muted");
        const from = lines.find((line) => line.valid_from)?.valid_from;
        const to = lines.map((line) => line.valid_to).filter(Boolean).sort().pop();
        const items = lines.map((line) => `${this.esc(line.name || line.item_code)} · ${UI.money(line.price, true)} / ${this.esc(UI.unit(line.uom))}${line.where && line.where !== "everywhere" ? ` · ${this.esc(line.where)}` : ""}`);
        return `<tr>
          <td><span class="doc-no">Version ${this.esc(version)}</span><div class="help">${state}</div></td>
          <td>${plural(lines.length, "item price")}<div class="help">${items.slice(0, 4).join("<br>")}${items.length > 4 ? `<br>+ ${plural(items.length - 4, "more price")}` : ""}</div></td>
          <td class="nowrap">${from ? this.esc(UI.date(from)) : "—"}${to ? `<div class="help">to ${this.esc(UI.date(to))}</div>` : ""}</td>
        </tr>`;
      });
    box.innerHTML = UI.card({
      title: "Price Versions",
      body: `<div class="table-wrap"><table class="data-table"><thead><tr><th>Version</th><th>Prices in this version</th><th>Valid</th></tr></thead><tbody>${rows.join("")}</tbody></table></div>
        ${contract.version_waiting ? UI.callout("warning", `Version ${contract.draft_version} is waiting`, "A person other than the one who entered it activates the version.") : ""}`,
    });
  },

  priceList(box, id, contract, refresh, compact = false) {
    if (!box) return;
    const rows = (contract.prices || []).map((price) => `<tr>
      <td><details class="more"><summary>${this.esc(price.name || "Item")}</summary>
        ${UI.facts([["Price basis", `Contract price · Version ${this.esc(price.version)}`],
          ["Minimum quantity", this.esc(formatQty(price.min_qty))], ["Lead time", price.lead_days == null ? "" : this.esc(plural(price.lead_days, "day"))],
          ["Applies at", this.esc(price.where || "Everywhere")]])}</details></td>
      <td>${UI.money(price.price, true)} <span class="cell-muted">${this.esc(UI.unit(price.uom))}</span><div class="help">From ${this.esc(formatQty(price.min_qty ?? "0"))}${price.lead_days !== null && price.lead_days !== undefined ? ` · ${plural(price.lead_days, "day")} lead time` : ""}</div></td>
      <td>${price.valid_from ? this.esc(UI.date(price.valid_from)) : "—"} → ${price.valid_to ? this.esc(UI.date(price.valid_to)) : "—"}<div class="help">Version ${this.esc(price.version)} ${price.status === "draft" ? UI.pill("Draft", "waiting") : price.status === "active" ? UI.pill("In force", "done") : this.esc(price.status)}</div></td>
      <td>${this.may("price.view") ? `<button type="button" class="btn btn-sm contract-price-view" data-item="${this.esc(price.item_code)}" data-location="${this.esc(price.location_code || "")}" aria-label="Price view of ${this.esc(price.name || price.item_code)}">Price view</button>` : `<span class="cell-muted">—</span>`}</td>
    </tr>`).join("");
    const regions = contract.regions || [];
    const places = regions.flatMap((region) => [[`r:${region.code}`, `${region.name} (region)`], ...(region.locations || []).map((location) => [`l:${location.code}`, location.name])]);
    const addLabel = contract.status === "active" ? "Add a draft price" : "Add a price";
    box.innerHTML = UI.card({
      title: "Price List",
      body: `${compact ? "" : rows ? `<div class="table-wrap"><table class="data-table"><thead><tr><th>Item and where</th><th>Price from</th><th>Valid and version</th><th><span class="sr-only">Price view</span></th></tr></thead><tbody>${rows}</tbody></table></div>` : '<p class="cell-muted">No prices yet.</p>'}
        <details class="more"><summary>How new prices take effect</summary><div class="help">${contract.status === "active"
          ? "A new price is a draft of the next version and is used only after another person activates it."
          : "Prices on a draft contract become part of its first version."}</div></details>
        ${contract.can_manage ? `<details class="more"${rows && !compact ? "" : " open"}><summary>Add a price</summary><form id="contractPriceForm" class="form-grid">
          ${this.itemPicker()}<label>Unit<input name="uom"></label><label>Price before GST<input name="price" type="number" min="0" step="any" required></label>
          <label>From quantity<input name="min_qty" type="number" min="0" step="any"></label><label>Lead time (days)<input name="lead_days" type="number" min="0"></label>
          ${UI.filterDateField({ label: "Valid from", name: "valid_from" })}${UI.filterDateField({ label: "Valid to", name: "valid_to" })}
          <label>Where it applies<select name="where"><option value="">Everywhere</option>${places.map(([value, label]) => `<option value="${this.esc(value)}">${this.esc(label)}</option>`).join("")}</select></label>
          ${UI.formActions({ primary: `<button type="submit" class="btn btn-primary" id="addContractPrice">${addLabel}</button>` })}<span id="contractPriceNote" class="field-error" role="alert"></span>
        </form></details>` : ""}
        <div id="contractPriceView"></div>`,
    });
    box.querySelectorAll(".contract-price-view").forEach((button) => button.addEventListener("click", () => PriceView.open(box.querySelector("#contractPriceView"), button.dataset.item, button.dataset.location || null)));
    const form = box.querySelector("#contractPriceForm");
    this.prepareDateFields(form, ["valid_from", "valid_to"]);
    if (form) this.wireItemPicker(form);
    if (form) form.addEventListener("submit", (event) => {
      event.preventDefault();
      const data = this.readForm(form);
      if (!data) return;
      this.run(box.querySelector("#addContractPrice"), box.querySelector("#contractPriceNote"), async () => {
        const where = data.where || ""; delete data.where;
        data.location_code = where.startsWith("l:") ? where.slice(2) : null;
        data.region_code = where.startsWith("r:") ? where.slice(2) : null;
        await this.post(`/api/contracts/${encodeURIComponent(id)}/prices`, data, "The price was not added.");
        UI.actionToast({ number: id, outcome: contract.status === "active" ? "draft price added" : "price added",
          next: { message: contract.status === "active" ? "Submit the price version for activation" : "Review the draft contract" }, href: this.href(id) });
        await refresh();
      });
    });
  },

  /** The one decision bar: activate the contract, or submit, activate, reject or withdraw its draft price version. */
  decision(box, id, contract, refresh) {
    if (!box) return;
    const v = contract.draft_version;
    const versionActions = [];
    if (contract.can_submit_version) versionActions.push(["submit", `Send version ${v} for activation`]);
    if (contract.can_activate_version) versionActions.push(["activate", `Activate version ${v}`], ["reject", `Reject version ${v}`]);
    if (contract.can_manage && contract.status === "active" && v) versionActions.push(["withdraw", `Withdraw draft version ${v}`]);
    // The contract's own activation comes first; if it is not available, the first version action is the primary one.
    const primary = contract.can_activate ? "activateContract"
      : versionActions.find(([action]) => action === "submit" || action === "activate")?.[0];
    const activate = contract.can_activate && !contract.activation_refused
      ? '<button type="button" class="btn btn-primary" id="activateContract">Activate contract</button>' : "";
    if (!activate && !versionActions.length) { box.innerHTML = ""; return; }
    const needsReason = (action) => action === "reject" || action === "withdraw";
    const withReason = versionActions.some(([action]) => needsReason(action));
    const versionButton = ([action, label]) => `<button type="button" class="btn${primary === action ? " btn-primary" : " btn-sm"}" data-contract-action="${action}">${this.esc(label)}</button>`;
    box.innerHTML = UI.decisionBar({
        label: "Contract decision",
        fields: withReason ? '<label class="field">Reason for rejecting or withdrawing<input id="contractDecisionReason"></label>' : "",
        actions: `${activate}${versionActions.map(versionButton).join("")}
          <span id="contractDecisionNote" class="field-error" role="alert"></span>`,
      });
    const note = box.querySelector("#contractDecisionNote");
    const done = { submit: "Version sent for activation.", activate: "Version activated.", reject: "Version rejected.", withdraw: "Draft withdrawn." };
    const activateButton = box.querySelector("#activateContract");
    if (activateButton) activateButton.addEventListener("click", () => this.run(activateButton, note, async () => {
      await this.post(`/api/contracts/${encodeURIComponent(id)}/activate`, {}, "The contract was not activated.");
      UI.actionToast({ number: id, outcome: "activated", next: { message: "Contract prices are in force" }, href: this.href(id) });
      await refresh();
    }));
    box.querySelectorAll("[data-contract-action]").forEach((button) => button.addEventListener("click", () => this.run(button, note, async () => {
      const action = button.dataset.contractAction;
      const field = box.querySelector("#contractDecisionReason");
      const reason = field ? field.value.trim() : "";
      if (needsReason(action)) {
        if (!reason) throw new Error("A reason is needed to reject or withdraw a version.");
        const what = action === "reject" ? `Reject version ${v} of ${contract.title}?` : `Withdraw draft version ${v} of ${contract.title}?`;
        if (!await UI.confirmAction({
          title: what, message: "The prices in force stay. Draft prices do not take effect.",
          confirmLabel: action === "reject" ? "Reject version" : "Withdraw draft", danger: true,
        })) return;
      }
      await this.post(`/api/contracts/${encodeURIComponent(id)}/versions/${action}`, action === "submit" ? {} : { reason, note: reason }, "That did not work.");
      UI.actionToast({ number: id, outcome: done[action], next: { message: action === "submit" ? "Waiting for an independent approver" : "Review the contract prices" }, href: this.href(id) });
      await refresh();
    })));
  },

  orderHistory(box, contract) {
    if (!box) return;
    const orders = contract.orders || [];
    box.innerHTML = UI.card({
      title: "Ordered Against This Contract",
      body: orders.length ? `<div class="table-wrap"><table class="data-table"><thead><tr><th>Order</th><th>Status</th><th>Before tax</th></tr></thead><tbody>${orders.map((order) => `<tr><td>${UI.documentNumber(order.id, { href: `#/purchase-orders/${encodeURIComponent(order.id)}` })}<div class="help">Placed ${order.created_at ? this.esc(UI.date(order.created_at)) : "—"}</div></td><td>${statusBadge(order.status)}</td><td>${UI.wholeMoney(order.amount)}</td></tr>`).join("")}</tbody></table></div>` : UI.emptyState({ title: "No orders yet", text: "An order on this contract's prices appears here, and counts against its ceiling.", icon: "ti-file-invoice", compact: true }),
    });
  },

  usage(box, contract) {
    if (!box) return;
    // the meter's width and its tone are drawing only; every figure in words is the server's
    const pct = contract.pct_used === null || contract.pct_used === undefined ? null : Math.max(0, Math.min(100, Number(contract.pct_used)));
    const high = pct !== null && pct >= 90;
    const room = contract.value ? (Number(contract.remaining) ? UI.wholeMoney(contract.remaining) : "Nothing left") : "No ceiling";
    box.innerHTML = UI.card({
      title: "Used Against Ceiling",
      body: `<div class="stat-grid u-mb-3">
        ${UI.kpi({ label: "Used before tax", value: UI.wholeMoney(contract.used) })}
        ${UI.kpi({ label: "Room left", value: room, tone: high ? "danger" : "" })}
      </div>${contract.value ? `<div class="meter${high ? " is-danger" : ""}" role="img" aria-label="${this.esc(`${contract.pct_used}% of the contract ceiling used`)}"><span style="width:${pct}%"></span></div><p class="help">Used ${UI.money(contract.used, true)} · Ceiling ${UI.money(contract.value, true)} · ${this.esc(contract.pct_used)}%</p>` : '<p class="help">No ceiling is recorded for this contract.</p>'}`,
    });
  },

  /** The contract's term, the supplier's acceptance, the award it came from, and the terms agreed with it. */
  term(box, contract) {
    if (!box) return;
    let acceptance = "Not an award contract.";
    if (contract.source_rfq) {
      acceptance = contract.supplier_declined_at ? `Declined${contract.decline_reason ? `: ${this.esc(contract.decline_reason)}` : ""}` : contract.supplier_accepted_at ? `Accepted by ${this.esc(contract.supplier_accepted_by)} on ${this.esc(UI.date(contract.supplier_accepted_at))}` : "Waiting for the supplier to accept.";
    }
    // stored terms read "Payment terms: NET30" and "Delivery: for_destination": the value is turned into words
    const words = (line) => {
      const [label, ...rest] = line.split(":");
      if (!rest.length) return line;
      const value = rest.join(":").trim();
      const key = label.trim().toLowerCase();
      const said = key.startsWith("payment") ? Terms.payment(value) : key.startsWith("delivery") ? Terms.delivery(value) : Terms.plain(value);
      return `${label.trim()}: ${said}`;
    };
    const terms = String(contract.terms || "").split("\n").map((line) => line.trim()).filter(Boolean).map(words);
    box.innerHTML = UI.card({
      title: "Term and Agreed Terms",
      body: `${UI.facts([
        ["Valid from", contract.start_date ? this.esc(UI.date(contract.start_date)) : "—"],
        ["Valid to", contract.end_date ? this.esc(UI.date(contract.end_date)) : "—"],
        ["Supplier acceptance", acceptance],
        ...(contract.source_rfq ? [["Source award", `${UI.documentNumber(contract.source_rfq, { href: Auth.can("rfq.create", "rfq.send", "po.approve", "contract.manage", "contract.activate", "audit.view") ? `#/rfqs/${encodeURIComponent(contract.source_rfq)}` : "" })}`]] : []),
        ["Agreed terms", terms.length ? `<ul class="u-plain-list">${terms.map((line) => `<li>${this.esc(line)}</li>`).join("")}</ul>` : "No terms recorded."],
      ])}<p class="help">Create a contract to renew.</p>`,
    });
  },

  async marketPanel(box, id, market) {
    if (!box) return;
    if (!this.may("price.view")) {
      box.innerHTML = UI.callout("info", "Read only", "Only a person with market price access can see this evidence. A benchmark never changes this contract's price.");
      return;
    }
    try { market ||= await API.getJSON(`/api/contracts/${encodeURIComponent(id)}/market`); }
    catch { if (document.body.contains(box)) box.innerHTML = UI.card({ title: "Market Evidence", body: UI.errorState({ title: "Market evidence could not load", text: "The contract remains valid. Reload to try this panel again." }) }); return; }
    if (!document.body.contains(box)) return;
    const e = this.esc;
    const canReview = this.may("rfq.create");
    const rows = (market.prices || []).map((price) => `<tr>
      <td>${e((price.latest_benchmark && price.latest_benchmark.item_name) || price.item_code)}<div class="help doc-no">${e(price.item_code)} · ${e(price.where)}</div></td>
      <td>${UI.money(price.contract_price, true)} / ${e(UI.unit(price.uom))}<div class="help">Contract · ${price.latest_benchmark ? `${UI.money(price.latest_benchmark.price, true)} / ${e(UI.unit(price.latest_benchmark.uom))} benchmark, ${e(UI.date(price.latest_benchmark.effective_date))} · ${e(price.latest_benchmark.source_name)}` : "no benchmark counts"}</div></td>
      <td>${price.gap_inr !== null ? `${UI.money(price.gap_inr, true)} (${e(contractPct(price.gap_pct))}%)${price.saving !== null ? `<div class="help">Saving ${UI.money(price.saving, true)} on ${e(formatQty(price.relevant_qty))} ${e(UI.unit(price.uom))}</div>` : ""}` : "—"}
        <details><summary>${price.above_thresholds ? UI.pill("Above", "waiting") : UI.pill("Below", "done")} <span class="help">Threshold details</span></summary>
          <div class="help">${e(price.why)} · ${e(UI.ruleWords(price.rule))}</div></details></td>
      <td>${price.review ? `Open (${e(String(price.review.trigger).replace(/_/g, " "))})` : "—"}</td>
    </tr>`).join("");
    const reviews = market.reviews || [];
    box.innerHTML = UI.card({
      title: "Market Evidence",
      body: `${rows ? `<div class="table-wrap"><table class="data-table"><thead><tr><th>Item</th><th>Contract and market</th><th>Gap and thresholds</th><th>Review</th></tr></thead><tbody>${rows}</tbody></table></div>` : '<p class="cell-muted">No price is in force today.</p>'}
        ${reviews.length ? `<div class="section-title">Open reviews</div><div class="u-stack-sm">${reviews.map((review) => `<div class="panel u-m-0"><strong>${e(review.title)}</strong>
          ${review.note ? `<details><summary>Review details</summary><div class="help">${e(review.note.ai_note || review.note.summary)}
            ${review.note.ai_note ? "<small>AI wording, checked against the figures</small>" : ""}</div></details>` : ""}
          ${canReview ? `<button type="button" class="btn btn-sm period-review-start u-mt-2" data-task="${e(review.task_id)}">Start a period RFQ</button>` : ""}</div>`).join("")}</div>` : ""}
        <div class="section-title">Ask for a review</div>
        ${canReview ? `<form id="contractReviewForm" class="form-grid"><label>Reason for review<input name="reason" required></label>${UI.formActions({ primary: '<button type="submit" class="btn btn-primary" id="askContractReview">Request review</button>' })}</form>` : UI.callout("info", "Read only", "Only a buyer can ask for a strategic review or start a period RFQ.")}
        <span id="contractReviewNote" class="field-error" role="alert"></span>`,
    });
    const note = box.querySelector("#contractReviewNote");
    const form = box.querySelector("#contractReviewForm");
    if (form) form.addEventListener("submit", (event) => {
      event.preventDefault();
      this.run(box.querySelector("#askContractReview"), note, async () => {
        const data = await this.post("/api/reviews", { trigger: "buyer", contract_code: id, reason: form.elements.reason.value.trim() }, "No review was opened.");
        UI.actionToast({ number: id, outcome: data.joined ? "added to an open review" : "review opened", next: { message: "Buyer to review market evidence" }, href: this.href(id) });
        await this.marketPanel(box, id);
      });
    });
    box.querySelectorAll(".period-review-start").forEach((button) => button.addEventListener("click", () => this.run(button, note, async () => {
      const pre = await API.getJSON(`/api/reviews/${encodeURIComponent(button.dataset.task)}/period-rfq`).catch(() => ({ detail: "The review could not be read." }));
      if (!pre.lines) throw new Error(this.detailText(pre, "The review cannot start an RFQ."));
      const what = pre.lines.map((line) => `${line.item_code} ${formatQty(line.suggested_qty)}`).join(", ");
      if (!await UI.confirmAction({
        title: "Draft a quotation request?", confirmLabel: "Draft request",
        message: `Ask prices for ${UI.date(pre.period_from)} to ${UI.date(pre.period_to)} at ${pre.locations[0]}: ${what}. These are estimates, not a commitment. A buyer confirms sending.`,
      })) return;
      const data = await this.post("/api/rfqs/period", {
        location_code: pre.locations[0], period_from: pre.period_from, period_to: pre.period_to,
        lines: pre.lines.map((line) => ({ item_code: line.item_code, qty: line.suggested_qty })), review_task_id: Number(button.dataset.task),
      }, "No RFQ was made.");
      const href = `#/rfqs/${encodeURIComponent(data.rfq_no)}`;
      UI.actionToast({ number: data.rfq_no, outcome: "drafted", next: { message: "Buyer to confirm sending" }, href });
      window.location.hash = href;
    })));
    return market;
  },

  uploadReportHtml(report) {
    const changed = report.changed || [];
    const rejected = report.rejected || [];
    return `Loaded ${this.esc(report.loaded)} unverified, ${this.esc(report.skipped)} loaded before${changed.length ? `, ${this.esc(plural(changed.length, "row"))} already loaded with another price (not applied: lines ${changed.map((row) => this.esc(row.line)).join(", ")})` : ""}.${rejected.length ? `<ul class="u-list u-warning u-mt-2">${rejected.map((row) => `<li>Line ${this.esc(row.line)}: ${this.esc(row.reason)}</li>`).join("")}</ul>` : ""}`;
  },
};

const ForwardBuysView = Object.assign(Object.create(RequisitionsView), {
  forecast(f) {
    const points = (f.months || []).map((row) => ({ label: UI.month(row.month), value: row.expected_price }));
    if (!points.length) return "";
    return UI.card({ title: "Price forecast",
      sub: f.benchmark?.source_name ? `Based on ${f.benchmark.source_name}` : "",
      body: Charts.line({ title: "Expected prices by demand month", points, format: (value) => UI.wholeMoney(value) }) });
  },

  risks(f) {
    const limits = { budget: "Budget available", shelf_life: "Shelf life", storage: "Storage capacity",
      max_cover_months: "Maximum demand cover", need: "Net demand after available stock", holding: "Holding cost" };
    return limits[f.limit] ? UI.card({ title: "Risks", body: UI.facts([["Limiting factor", limits[f.limit]]]) }) : "";
  },

  forwardItems(f) {
    return this.forecast(f) + this.risks(f) + RequisitionsView.forwardItems.call(this, f);
  },

  async render(container, params) {
    const turn = Router.turn;
    await this.renderForwardBuys(container, params);
    if (params.id || turn !== Router.turn) return;
    const table = container.querySelector("#tableWrap");
    if (!table) return;
    const host = document.createElement("div");
    host.className = "u-mb-3";
    host.hidden = true;
    table.before(host);
    let featured;
    const show = async () => {
      const row = table.querySelector("tr[data-row-key]:not([hidden])");
      const key = row?.dataset.rowKey;
      const signature = key ? JSON.stringify([key, row.querySelector('[data-column="status"]')?.textContent]) : "";
      if (signature === featured) return;
      featured = signature;
      if (!key) {
        host.hidden = true;
        host.replaceChildren();
        return;
      }
      host.hidden = false;
      host.innerHTML = UI.loadingState(3, "Loading forward-buy proposal");
      const f = await API.getJSON(`/api/forward-buys/${encodeURIComponent(key)}`).catch(() => null);
      if (!host.isConnected || featured !== signature || turn !== Router.turn) return;
      if (!f) {
        host.innerHTML = '<p class="cell-muted" role="status">The forward-buy proposal could not load.</p>';
        return;
      }
      const stats = [
        { label: "Quantity", value: this.quantity(f.accepted_qty ?? f.qty, f.uom) },
        { label: "Existing stock cover", value: f.cover == null ? "No data yet" : this.quantity(f.cover, f.base_uom || f.uom) },
        { label: "Price now", value: UI.wholeMoney(f.price_now) },
        { label: "Gross saving", value: UI.wholeMoney(f.gross_saving) },
        { label: "Holding cost", value: UI.wholeMoney(f.holding_cost) },
        { label: "Net saving", value: UI.wholeMoney(f.accepted_net_saving ?? f.net_saving) },
      ];
      host.innerHTML = UI.card({ title: f.item_name || "Forward-buy proposal", sub: `FB-${f.id}`,
        actions: `<a class="btn btn-sm" href="${this.forwardHref(f)}">Open proposal</a>`,
        body: this.forwardStatus(f) + UI.statStrip(stats) + this.forecast(f) + this.risks(f) + this.forwardInsight(f) });
    };
    this.observer = new MutationObserver(() => { void show(); });
    this.observer.observe(table, { childList: true, subtree: true, attributes: true, attributeFilter: ["hidden"] });
    await show();
  },

  unmount() {
    this.observer?.disconnect();
  },
});

document.addEventListener("DOMContentLoaded", () => {
  Router.register("forward-buys", ForwardBuysView);
}, { once: true });
