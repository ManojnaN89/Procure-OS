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
    return values;
  },

  backLink() {
    return Router.context?.menu ? "" : UI.backLink("#/contracts", "Contracts");
  },

  async render(container, params) {
    await Labels.load();
    if (params && params.id) return this.detail(container, masterCode(params.id));
    if (Router.context?.tab?.key === "market-prices" || params?.tab === "market") return this.renderMarket(container);
    return this.list(container, params?.search);
  },

  async list(container, search = "") {
    this.forming = false;
    container.innerHTML = `
      <div class="page-header page-header-row">
        <h1>Contracts</h1>
        <div class="page-actions">
          ${Router.context?.menu?.key === "supplier-management" ? "" : '<a class="btn btn-sm" href="#/contracts?tab=market">Market prices</a>'}
          ${this.may("contract.manage") ? '<button type="button" class="btn btn-primary" id="newContractBtn">Store contract</button>' : ""}
        </div>
      </div>
      <div id="contractForm"></div>
      <div class="table-toolbar"><label class="table-search"><span class="sr-only">Search contracts</span>
        <input id="listSearch" type="search" placeholder="Search contracts" value="${this.esc(search)}"></label></div>
      <div class="cell-muted u-mb-3" id="contractSummary" role="status"></div>
      <div id="tableWrap">${UI.skeletonRows(4, "Loading contracts")}</div>
      <div id="contractPreview"></div>`;
    const wrap = container.querySelector("#tableWrap");
    const searchInput = container.querySelector("#listSearch");
    container.querySelector("#newContractBtn")?.addEventListener("click", () => this.onboarding(container.querySelector("#contractForm")));
    try {
      const rows = await API.listContracts();
      if (!wrap.isConnected) return;
      container.querySelector("#contractSummary").textContent =
        `${plural(rows.length, "contract")} · ${plural(rows.filter((row) => row.status === "active").length, "active contract")}`;
      wrap.innerHTML = UI.dataTable({
        label: "Contracts", open: true, minWidth: 960,
        columns: [
          { key: "contract", label: "Contract" }, { key: "ref", label: "Reference", width: 153 },
          { key: "supplier", label: "Supplier", width: 202 },
          { key: "status", label: "Status", width: 103 },
          { key: "ceiling", label: "Ceiling ex. GST", numeric: true, width: 145 },
          { key: "used", label: "Used", numeric: true, width: 120 },
          { key: "remaining", label: "Available", numeric: true, width: 120 },
          { key: "end", label: "Ends", width: 111 },
        ],
        rows: rows.map((contract) => ({
          key: contract.id,
          values: { ceiling: contract.value, used: contract.used, remaining: contract.remaining, end: contract.end_date },
          cells: {
            contract: UI.recordButton(contract.title), ref: `<span class="doc-no">${this.esc(contract.id)}</span>`,
            supplier: UI.tableText(contract.vendor?.name || "—"), status: this.statusPill(contract.status),
            ceiling: UI.wholeMoney(contract.value), used: UI.wholeMoney(contract.used), remaining: UI.wholeMoney(contract.remaining),
            end: UI.date(contract.end_date),
          },
        })),
        empty: "No contracts",
      });
      const table = UI.bindTable(wrap, {
        onOpen: (key, opener) => this.previewContract(rows.find((row) => row.id === key), opener, table),
      });
      UI.bindSearch(searchInput, (query) => { Router.rememberFilters({ search: query || null }); table.search(query); });
      table.search(searchInput.value);
    } catch (error) {
      if (wrap.isConnected) wrap.innerHTML = error.status === 403
        ? UI.noAccess({ what: "rate contracts", error }) : UI.errorState({ title: "Contracts could not load" });
    }
  },

  previewContract(contract, opener, table) {
    const host = document.getElementById("contractPreview");
    if (!host || host.firstElementChild) return;
    table.select(contract.id);
    UI.openPreview(host, {
      id: "contractListPanel", title: contract.title, number: contract.id, status: this.statusPill(contract.status),
      href: `#/contracts/${encodeURIComponent(contract.id)}`,
      facets: [
        ["Supplier", this.esc(contract.vendor?.name || "—")], ["Ends", UI.date(contract.end_date)],
        ["Ceiling ex. GST", UI.money(contract.value, true)], ["Used", UI.money(contract.used, true)],
        ["Available", UI.money(contract.remaining, true)],
        ["Ceiling used", contract.pct_used == null ? "—" : `${this.esc(contract.pct_used)}%`],
      ],
    }, { opener, onClose: () => table.select(null) });
  },

  async renderMarket(container) {
    container.innerHTML = `<div class="page-header page-header-row"><h1>Market prices</h1>
      ${Router.context?.menu?.key === "supplier-management" ? "" : '<div class="page-actions"><a class="btn btn-sm" href="#/contracts">Contracts</a></div>'}
    </div><div id="marketWrap">${UI.skeletonRows(4, "Loading market prices")}</div>`;
    await this.market(container.querySelector("#marketWrap"));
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
        <label>Supplier<select name="supplier_code" required>${active.map((supplier) => `<option value="${this.esc(supplier.id)}">${this.esc(supplier.name)}</option>`).join("")}</select></label>
        <label>Contract type<select name="type"><option value="rate_contract">Rate contract</option><option value="framework">Framework agreement</option><option value="service_contract">Service contract</option></select></label>
        ${UI.filterDateField({ label: "Valid from", name: "valid_from" })}
        ${UI.filterDateField({ label: "Valid to", name: "valid_to" })}
        <label>Ceiling before tax<input type="number" min="0" step="any" name="max_value" placeholder="Optional"></label>
        <label>Payment terms<select name="payment_terms_code"><option value="">—</option>${paymentTerms.map((term) => `<option value="${this.esc(term.code)}">${this.esc(term.name)} (${this.esc(term.code)})</option>`).join("")}</select></label>
        <label>Delivery terms<input name="delivery_terms"></label>
        <label>Freight terms<input name="freight_terms"></label>
        <label>Warranty (months)<input type="number" min="0" name="warranty_months"></label>
        <label>Service levels<textarea name="sla_text" rows="3"></textarea></label>
        <div class="form-actions"><button type="submit" class="btn btn-primary" id="saveContract">Store contract</button><button type="button" class="btn" id="cancelContract">Cancel</button></div>
        <span id="contractCreateNote" class="field-error" role="alert"></span>
      </form>`,
    });
    if (!active.length) box.querySelector("#contractCreateForm").insertAdjacentHTML("afterbegin", UI.callout("warning", "No active supplier is available", "Activate a supplier before storing a contract with it."));
    box.querySelector("#cancelContract").addEventListener("click", () => { this.forming = false; box.innerHTML = ""; });
    const create = box.querySelector("#contractCreateForm");
    this.prepareDateFields(create, ["valid_to"]);
    create.addEventListener("submit", (event) => {
      event.preventDefault();
      const fields = this.readForm(create);
      if (!fields) return;
      this.run(box.querySelector("#saveContract"), box.querySelector("#contractCreateNote"), async () => {
        const data = await this.post("/api/contracts", fields, "The contract was not stored.");
        this.forming = false;
        UI.toast("Contract stored as a draft. Add its prices next.", "success");
        window.location.hash = `#/contracts/${encodeURIComponent(data.id)}`;
      });
    });
  },

  /** Market prices: the benchmarks on file, and (for a person who enters them) a form and an upload, folded away. */
  async market(wrap) {
    if (!wrap) return;
    if (!this.may("price.view")) {
      wrap.innerHTML = UI.callout("info", "Read only", "Only a person with market price access can see these prices. Market evidence never changes a contract price.");
      return;
    }
    let data;
    try { data = await API.getJSON("/api/benchmarks"); }
    catch { if (document.body.contains(wrap)) wrap.innerHTML = UI.errorState({ title: "Market prices could not load", text: "Reload the page to try again." }); return; }
    if (!document.body.contains(wrap)) return;
    const e = this.esc;
    const tones = { verified: "done", unverified: "waiting", rejected: "blocked" };
    const kinds = [["index", "Index"], ["price_list", "Price list"], ["market_survey", "Market survey"], ["other", "Other"]];
    const kindWords = Object.fromEntries(kinds);
    const columns = [
      { key: "item", label: "Item" }, { key: "price", label: "Price", numeric: true, width: 120 },
      { key: "date", label: "Effective date", width: 115 }, { key: "region", label: "Region", width: 145 },
      { key: "source", label: "Source", width: 145 }, { key: "status", label: "Status", width: 125 },
      { key: "counts", label: "Counts", width: 88 },
    ];
    const rows = data.benchmarks.map((benchmark) => ({
      key: benchmark.id, values: { price: benchmark.price, date: benchmark.effective_date },
      cells: {
        item: UI.recordButton(benchmark.item_name || "Item"),
        price: `${UI.wholeMoney(benchmark.price)} <span class="cell-muted">${e(UI.unit(benchmark.uom))}</span>`,
        date: UI.date(benchmark.effective_date),
        region: UI.tableText(benchmark.region_name),
        source: UI.tableText(benchmark.source_name),
        status: UI.statusChip(this.BENCHMARK_WORDS[benchmark.status] || benchmark.status, tones[benchmark.status]),
        counts: benchmark.counts ? "Yes" : "No",
      },
    }));
    const entry = `<details class="more" id="benchmarkEntry"${data.benchmarks.length ? "" : " open"}><summary>Add or upload benchmarks</summary>
      ${UI.card({ title: "Add a Benchmark", body: data.can_enter ? `<form id="benchmarkAddForm" class="form-grid">
        <label>Item code<input name="item_code" required></label><label>Price before GST<input name="price" type="number" min="0" step="any" required></label><label>Unit<input name="uom" required></label>
        <label>Basis<select name="basis"><option value="delivered">Delivered</option><option value="ex_works">Ex works</option></select></label>${UI.filterDateField({ label: "Effective date", name: "effective_date" })}<label>Region code<input name="region_code" placeholder="Empty: national"></label>
        <label>Source kind<select name="source_kind">${kinds.map(([value, label]) => `<option value="${value}">${label}</option>`).join("")}</select></label><label>Source name<input name="source_name" required></label><label>Source reference<input name="source_ref" placeholder="URL or document"></label><label>Note<input name="note"></label>
        <div class="form-actions"><button type="submit" class="btn btn-primary" id="addBenchmark">Add benchmark</button></div><span id="benchmarkNote" class="field-error" role="alert"></span>
      </form>` : `<p class="cell-muted">Read only.</p>` })}
      ${UI.card({ title: "Upload a Sheet", body: data.can_enter ? `<div class="btn-row"><button type="button" class="btn" id="benchmarkTemplate">Download template</button><label class="btn">Choose sheet<input type="file" id="benchmarkFile" accept=".csv,.xlsx" hidden></label><button type="button" class="btn" id="benchmarkUpload">Upload</button></div><div id="benchmarkUploadResult" class="u-mt-2" role="status"></div>` : `<p class="cell-muted">Read only.</p>` })}
    </details>`;
    const query = wrap.querySelector("#marketSearch")?.value || Router.context?.params.search || "";
    wrap.innerHTML = `${entry}
      <div class="table-toolbar"><label class="table-search"><span class="sr-only">Search market prices</span>
        <input id="marketSearch" type="search" placeholder="Search market prices" value="${e(query)}"></label></div>
      <div id="benchmarkTable">${UI.dataTable({ label: "Market prices", columns, rows, open: true, empty: "No market prices" })}</div>
      <div id="benchmarkPreview"></div>`;
    const table = UI.bindTable(wrap.querySelector("#benchmarkTable"), { onOpen: (key, opener) => {
      const benchmark = data.benchmarks.find((row) => String(row.id) === key);
      this.previewBenchmark(wrap, benchmark, kindWords, data.can_verify, opener, table);
    } });
    UI.bindSearch(wrap.querySelector("#marketSearch"), (words) => {
      Router.rememberFilters({ search: words || null });
      table.search(words);
    });
    table.search(query);
    const add = wrap.querySelector("#benchmarkAddForm");
    this.prepareDateFields(add);
    if (add) add.addEventListener("submit", (event) => {
      event.preventDefault();
      const fields = this.readForm(add);
      if (!fields) return;
      this.run(wrap.querySelector("#addBenchmark"), wrap.querySelector("#benchmarkNote"), async () => {
        await this.post("/api/benchmarks", fields, "The benchmark was not added.");
        UI.toast("Benchmark added. A second person verifies it.", "success");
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
          inputs: [file], buttons: [upload],
          problem: (data) => !data.loaded && !data.changed && !data.skipped ? data.rejected?.[0]?.reason : "",
          success: (data) => `loaded: ${plural(data.loaded, "benchmark")}`,
        });
        if (!result.ok) throw new Error(this.detailText(result.data, "The sheet was not loaded."));
        await this.market(wrap);
        const again = wrap.querySelector("#benchmarkUploadResult");
        if (again) {
          again.innerHTML = this.uploadReportHtml(result.data);
          const details = wrap.querySelector("#benchmarkEntry");
          if (details) details.open = true;
        }
      });
    });
  },

  previewBenchmark(wrap, benchmark, kindWords, canVerify, opener, table) {
    const host = wrap.querySelector("#benchmarkPreview");
    if (host.firstElementChild) return;
    const e = this.esc;
    const review = canVerify && benchmark.status === "unverified";
    const tones = { verified: "approved", unverified: "waiting", rejected: "rejected" };
    const status = UI.statusChip(this.BENCHMARK_WORDS[benchmark.status] || benchmark.status, tones[benchmark.status]);
    table.select(String(benchmark.id));
    const panel = UI.openPreview(host, {
      id: "benchmarkPanel", title: benchmark.item_name || "Market price", number: benchmark.item_code, status,
      facets: [
        ["Price", `${UI.money(benchmark.price, true)} ${e(UI.unit(benchmark.uom))}`],
        ["Effective date", UI.date(benchmark.effective_date)], ["Region", e(benchmark.region_name)],
        ["Source", e(benchmark.source_name)],
      ],
      body: UI.facts([
        ["Basis", e(this.BASIS_WORDS[benchmark.basis] || String(benchmark.basis || "").replace(/_/g, " "))],
        ["Source type", e(kindWords[benchmark.source_kind] || String(benchmark.source_kind || "").replace(/_/g, " "))],
        ["Reference", e(benchmark.source_ref)], ["Age", e(plural(benchmark.age_days, "day"))],
        ["Verified by", benchmark.status === "verified" ? e(benchmark.verified_by) : ""],
        ["Rejection reason", e(benchmark.rejected_reason)], ["Counts", benchmark.counts ? "Yes" : e(UI.displayText(benchmark.why))],
      ]),
      footer: review ? `<div class="btn-row">
        <button type="button" class="btn btn-primary" id="verifyBenchmark">Verify benchmark</button>
        <details class="more"><summary class="btn btn-sm">More actions</summary>
          <label class="field">Rejection reason<input id="benchmarkReason"></label>
          <button type="button" class="btn btn-danger" id="benchmarkRejectSend">Reject benchmark</button>
        </details>
        <span class="field-error" role="alert" id="benchmarkActionNote"></span>
      </div>` : "",
    }, { opener, onClose: () => table.select(null) });
    if (!review) return;
    const note = panel.querySelector("#benchmarkActionNote");
    const verify = panel.querySelector("#verifyBenchmark");
    const reject = panel.querySelector("#benchmarkRejectSend");
    const reason = panel.querySelector("#benchmarkReason");
    const action = (button, verb, body) => this.run(button, note, async () => {
      await this.post(`/api/benchmarks/${encodeURIComponent(benchmark.id)}/${verb}`, body, "Benchmark could not be updated.");
      UI.toast(verb === "verify" ? "Benchmark verified." : "Benchmark rejected.", "success");
      await this.market(wrap);
    });
    verify.onclick = () => action(verify, "verify", { note: "" });
    reject.onclick = () => {
      const value = reason.value.trim();
      UI.fieldError(reason, value ? "" : "Enter a reason.");
      if (!value) { reason.focus(); return; }
      action(reject, "reject", { reason: value });
    };
  },

  /**
   * The contract page: the decision (when there is one) above four tabs: how much of the ceiling is used with its term
   * and agreed terms; the prices with the market evidence behind them; the price versions; the orders placed on it.
   */
  async detail(container, id) {
    const head = (title) => `<div class="page-header page-header-row"><div>${this.backLink()}<h1>${title}</h1></div></div>`;
    container.innerHTML = `${head(`Contract ${this.esc(id)}`)}<div class="card"><div class="card-body">${UI.loadingState(5, "Loading this contract.")}</div></div>`;
    let contract;
    try { contract = await API.getContract(id); }
    catch (error) {
      if (document.body.contains(container) && error && error.status === 403) { container.innerHTML = `${head(`Contract ${this.esc(id)}`)}${UI.noAccess({ what: "this contract", error })}`; return; }
      if (document.body.contains(container)) container.innerHTML = `${head(`Contract ${this.esc(id)}`)}${UI.errorState({ title: "This contract could not load", text: "It may not be in the contract master, or the code in the address is not right.", action: '<a class="btn" href="#/contracts">Back to contracts</a>' })}`;
      return;
    }
    if (!document.body.contains(container)) return;
    if (contract.error) {
      container.innerHTML = `${head(`Contract ${this.esc(id)}`)}${UI.errorState({ title: "This contract could not load", text: contract.error, action: '<a class="btn" href="#/contracts">Back to contracts</a>' })}`;
      return;
    }
    const tabs = [
      { key: "usage", label: "Used against ceiling", html: `<div class="doc-layout"><div class="doc-main"><div id="contractUsage"></div></div><div class="doc-side"><div id="contractTerm"></div></div></div>` },
      { key: "prices", label: "Prices", html: `<div class="u-stack"><div id="contractPrices"></div><div id="contractMarket">${UI.loadingState(3, "Loading market evidence.")}</div></div>` },
      { key: "versions", label: "Versions", html: `<div id="contractVersions">${UI.loadingState(3, "Reading the price versions.")}</div>` },
      { key: "orders", label: "Orders", html: `<div id="contractOrders"></div>` },
    ];
    const title = contract.title || "Contract";
    const next = contract.version_waiting ? `Activate version ${contract.draft_version}`
      : contract.status === "draft" ? "Review contract" : "—";
    container.innerHTML = `
      ${this.backLink()}
      ${UI.objectHeader({
        title, number: title.includes(String(id)) ? "" : id, status: this.statusPill(contract.status),
        facets: [
          ["Supplier", this.esc(contract.vendor?.name || "—")], ["Owner", this.esc(contract.owner_name || "—")],
          ["Next step", this.esc(next)], ["Ceiling ex. GST", UI.money(contract.value, true)], ["Ends", UI.date(contract.end_date)],
        ],
      })}
      <div id="contractDecision"></div>
      ${UI.tabs("contractTabsDetail", tabs, "usage")}`;
    this.decision(document.getElementById("contractDecision"), id, contract);
    this.usage(document.getElementById("contractUsage"), contract);
    this.term(document.getElementById("contractTerm"), contract);
    this.priceList(document.getElementById("contractPrices"), id, contract);
    this.versions(document.getElementById("contractVersions"), contract);
    this.orderHistory(document.getElementById("contractOrders"), contract);
    this.marketPanel(document.getElementById("contractMarket"), id);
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

  priceList(box, id, contract) {
    if (!box) return;
    const rows = (contract.prices || []).map((price) => `<tr>
      <td><a href="#/items/${encodeURIComponent(price.item_code)}">${this.esc(price.name || price.item_code)}</a><div class="help doc-no">${this.esc(price.item_code)} · ${this.esc(price.where || "everywhere")}</div></td>
      <td>${UI.money(price.price, true)} <span class="cell-muted">${this.esc(UI.unit(price.uom))}</span><div class="help">From ${this.esc(formatQty(price.min_qty ?? "0"))}${price.lead_days !== null && price.lead_days !== undefined ? ` · ${plural(price.lead_days, "day")} lead time` : ""}</div></td>
      <td>${price.valid_from ? this.esc(UI.date(price.valid_from)) : "—"} → ${price.valid_to ? this.esc(UI.date(price.valid_to)) : "—"}<div class="help">Version ${this.esc(price.version)} ${price.status === "draft" ? UI.pill("Draft", "waiting") : price.status === "active" ? UI.pill("In force", "done") : this.esc(price.status)}</div></td>
      <td>${this.may("price.view") ? `<button type="button" class="btn btn-sm contract-price-view" data-item="${this.esc(price.item_code)}" data-location="${this.esc(price.location_code || "")}" aria-label="Price view of ${this.esc(price.name || price.item_code)}">Price view</button>` : `<span class="cell-muted">—</span>`}</td>
    </tr>`).join("");
    const regions = contract.regions || [];
    const places = regions.flatMap((region) => [[`r:${region.code}`, `${region.name} (region)`], ...(region.locations || []).map((location) => [`l:${location.code}`, location.name])]);
    const addLabel = contract.status === "active" ? "Add a draft price" : "Add a price";
    box.innerHTML = UI.card({
      title: "Price List",
      sub: contract.status === "active" ? "A new price is a draft of the next version and is used only after another person activates it." : "Prices on a draft contract become part of its first version.",
      body: `${rows ? `<div class="table-wrap"><table class="data-table"><thead><tr><th>Item and where</th><th>Price from</th><th>Valid and version</th><th><span class="sr-only">Price view</span></th></tr></thead><tbody>${rows}</tbody></table></div>` : '<p class="cell-muted">No prices yet.</p>'}
        ${contract.can_manage ? `<details class="more"${rows ? "" : " open"}><summary>Add a price</summary><form id="contractPriceForm" class="form-grid">
          <label>Item code<input name="item_code" required></label><label>Unit<input name="uom"></label><label>Price before GST<input name="price" type="number" min="0" step="any" required></label>
          <label>From quantity<input name="min_qty" type="number" min="0" step="any"></label><label>Lead time (days)<input name="lead_days" type="number" min="0"></label>
          ${UI.filterDateField({ label: "Valid from", name: "valid_from" })}${UI.filterDateField({ label: "Valid to", name: "valid_to" })}
          <label>Where it applies<select name="where"><option value="">Everywhere</option>${places.map(([value, label]) => `<option value="${this.esc(value)}">${this.esc(label)}</option>`).join("")}</select></label>
          <div class="form-actions"><button type="submit" class="btn" id="addContractPrice">${addLabel}</button></div><span id="contractPriceNote" class="field-error" role="alert"></span>
        </form></details>` : ""}
        <div id="contractPriceView"></div>`,
    });
    box.querySelectorAll(".contract-price-view").forEach((button) => button.addEventListener("click", () => PriceView.open(document.getElementById("contractPriceView"), button.dataset.item, button.dataset.location || null)));
    const form = box.querySelector("#contractPriceForm");
    this.prepareDateFields(form, ["valid_from", "valid_to"]);
    if (form) form.addEventListener("submit", (event) => {
      event.preventDefault();
      const data = this.readForm(form);
      if (!data) return;
      this.run(box.querySelector("#addContractPrice"), box.querySelector("#contractPriceNote"), async () => {
        const where = data.where || ""; delete data.where;
        data.location_code = where.startsWith("l:") ? where.slice(2) : null;
        data.region_code = where.startsWith("r:") ? where.slice(2) : null;
        await this.post(`/api/contracts/${encodeURIComponent(id)}/prices`, data, "The price was not added.");
        UI.toast(contract.status === "active" ? "Draft price added. Submit the version for activation." : "Price added.", "success");
        await this.detail(document.getElementById("appContent"), id);
      });
    });
  },

  /** The one decision bar: activate the contract, or submit, activate, reject or withdraw its draft price version. */
  decision(box, id, contract) {
    if (!box) return;
    const v = contract.draft_version;
    const versionActions = [];
    if (contract.can_submit_version) versionActions.push(["submit", `Send version ${v} for activation`]);
    if (contract.can_activate_version) versionActions.push(["activate", `Activate version ${v}`], ["reject", `Reject version ${v}`]);
    if (contract.can_manage && contract.status === "active" && v) versionActions.push(["withdraw", `Withdraw draft version ${v}`]);
    // The contract's own activation comes first; if it is not available, the first version action is the primary one.
    const primary = contract.can_activate ? "activateContract"
      : versionActions.find(([action]) => action === "submit" || action === "activate")?.[0];
    const activate = contract.can_activate ? `<button type="button" class="btn btn-primary" id="activateContract">Activate contract</button>` : "";
    if (!activate && !versionActions.length) { box.innerHTML = contract.activation_refused ? UI.callout("warning", "Activation is not available", this.esc(contract.activation_refused)) : ""; return; }
    const needsReason = (action) => action === "reject" || action === "withdraw";
    const withReason = versionActions.some(([action]) => needsReason(action));
    const versionButton = ([action, label]) => `<button type="button" class="btn${primary === action ? " btn-primary" : " btn-sm"}" data-contract-action="${action}">${this.esc(label)}</button>`;
    const overflow = withReason ? `<details class="suite-overflow"><summary class="btn btn-sm">More actions</summary>
      <div class="suite-overflow-body">${versionActions.filter(([action]) => needsReason(action)).map(versionButton).join("")}</div></details>` : "";
    box.innerHTML = `${contract.activation_refused ? UI.callout("warning", "Why activation is refused", this.esc(contract.activation_refused)) : ""}
      ${UI.decisionBar({
        label: "Contract decision",
        fields: withReason ? '<label class="field">Reason for rejecting or withdrawing<input id="contractDecisionReason"></label>' : "",
        actions: `${activate}${versionActions.filter(([action]) => !needsReason(action)).map(versionButton).join("")}${overflow}
          <span id="contractDecisionNote" class="field-error" role="alert"></span>`,
      })}`;
    const note = box.querySelector("#contractDecisionNote");
    const done = { submit: "Version sent for activation.", activate: "Version activated.", reject: "Version rejected.", withdraw: "Draft withdrawn." };
    const activateButton = box.querySelector("#activateContract");
    if (activateButton) activateButton.addEventListener("click", () => this.run(activateButton, note, async () => {
      await this.post(`/api/contracts/${encodeURIComponent(id)}/activate`, {}, "The contract was not activated.");
      UI.toast("Contract activated.", "success");
      await this.detail(document.getElementById("appContent"), id);
    }));
    box.querySelectorAll("[data-contract-action]").forEach((button) => button.addEventListener("click", () => this.run(button, note, async () => {
      const action = button.dataset.contractAction;
      const field = box.querySelector("#contractDecisionReason");
      const reason = field ? field.value.trim() : "";
      if (needsReason(action)) {
        if (!reason) throw new Error("A reason is needed to reject or withdraw a version.");
        const what = action === "reject" ? `Reject version ${v} of ${contract.title}?` : `Withdraw draft version ${v} of ${contract.title}?`;
        if (!window.confirm(`${what} Its draft prices are not used; the prices in force stay.`)) return;
      }
      await this.post(`/api/contracts/${encodeURIComponent(id)}/versions/${action}`, action === "submit" ? {} : { reason, note: reason }, "That did not work.");
      UI.toast(done[action], "success");
      await this.detail(document.getElementById("appContent"), id);
    })));
  },

  orderHistory(box, contract) {
    if (!box) return;
    const orders = contract.orders || [];
    box.innerHTML = UI.card({
      title: "Ordered Against This Contract",
      body: orders.length ? `<div class="table-wrap"><table class="data-table"><thead><tr><th>Order</th><th>Status</th><th>Before tax</th></tr></thead><tbody>${orders.map((order) => `<tr><td><a class="doc-no" href="#/purchase-orders/${encodeURIComponent(order.id)}">${this.esc(order.id)}</a><div class="help">Placed ${order.created_at ? this.esc(UI.date(order.created_at)) : "—"}</div></td><td>${statusBadge(order.status)}</td><td>${UI.wholeMoney(order.amount)}</td></tr>`).join("")}</tbody></table></div>` : UI.emptyState({ title: "No orders yet", text: "An order on this contract's prices appears here, and counts against its ceiling.", icon: "ti-file-invoice", compact: true }),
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
        ...(contract.source_rfq ? [["Source award", `<a href="#/rfqs/${encodeURIComponent(contract.source_rfq)}">${this.esc(contract.source_rfq)}</a>`]] : []),
        ["Agreed terms", terms.length ? `<ul class="u-plain-list">${terms.map((line) => `<li>${this.esc(line)}</li>`).join("")}</ul>` : "No terms recorded."],
      ])}<p class="help">Create a contract to renew.</p>`,
    });
  },

  async marketPanel(box, id) {
    if (!box) return;
    if (!this.may("price.view")) {
      box.innerHTML = UI.callout("info", "Read only", "Only a person with market price access can see this evidence. A benchmark never changes this contract's price.");
      return;
    }
    let market;
    try { market = await API.getJSON(`/api/contracts/${encodeURIComponent(id)}/market`); }
    catch { if (document.body.contains(box)) box.innerHTML = UI.card({ title: "Market Evidence", body: UI.errorState({ title: "Market evidence could not load", text: "The contract remains valid. Reload to try this panel again." }) }); return; }
    if (!document.body.contains(box)) return;
    const e = this.esc;
    const canReview = this.may("rfq.create");
    const rows = (market.prices || []).map((price) => `<tr>
      <td>${e((price.latest_benchmark && price.latest_benchmark.item_name) || price.item_code)}<div class="help doc-no">${e(price.item_code)} · ${e(price.where)}</div></td>
      <td>${UI.money(price.contract_price, true)} / ${e(UI.unit(price.uom))}<div class="help">Contract · ${price.latest_benchmark ? `${UI.money(price.latest_benchmark.price, true)} / ${e(UI.unit(price.latest_benchmark.uom))} benchmark, ${e(UI.date(price.latest_benchmark.effective_date))} · ${e(price.latest_benchmark.source_name)}` : "no benchmark counts"}</div></td>
      <td>${price.gap_inr !== null ? `${UI.money(price.gap_inr, true)} (${e(contractPct(price.gap_pct))}%)${price.saving !== null ? `<div class="help">Saving ${UI.money(price.saving, true)} on ${e(formatQty(price.relevant_qty))} ${e(UI.unit(price.uom))}</div>` : ""}` : "—"}<div class="help">${price.above_thresholds ? UI.pill("Above", "waiting") : UI.pill("Below", "done")} ${e(price.why)} · ${e(UI.ruleWords(price.rule))}</div></td>
      <td>${price.review ? `Open (${e(String(price.review.trigger).replace(/_/g, " "))})` : "—"}</td>
    </tr>`).join("");
    const reviews = market.reviews || [];
    box.innerHTML = UI.card({
      title: "Market Evidence",
      body: `${rows ? `<div class="table-wrap"><table class="data-table"><thead><tr><th>Item</th><th>Contract and market</th><th>Gap and thresholds</th><th>Review</th></tr></thead><tbody>${rows}</tbody></table></div>` : '<p class="cell-muted">No price is in force today.</p>'}
        ${reviews.length ? `<div class="section-title">Open reviews</div><div class="u-stack-sm">${reviews.map((review) => `<div class="panel u-m-0"><strong>${e(review.title)}</strong>${review.note ? `<div class="help">${e(review.note.ai_note || review.note.summary)}${review.note.ai_note ? ` ${UI.pill("AI wording, checked against the figures", "ai", { dot: false })}` : ""}</div>` : ""}${canReview ? `<button type="button" class="btn btn-sm period-review-start u-mt-2" data-task="${e(review.task_id)}">Start a period RFQ</button>` : ""}</div>`).join("")}</div>` : ""}
        <div class="section-title">Ask for a review</div>
        ${canReview ? `<form id="contractReviewForm" class="form-grid"><label>Why a review?<input name="reason" required></label><div class="form-actions"><button type="submit" class="btn" id="askContractReview">Ask for a review</button></div></form>` : UI.callout("info", "Read only", "Only a buyer can ask for a strategic review or start a period RFQ.")}
        <span id="contractReviewNote" class="field-error" role="alert"></span>`,
    });
    const note = box.querySelector("#contractReviewNote");
    const form = box.querySelector("#contractReviewForm");
    if (form) form.addEventListener("submit", (event) => {
      event.preventDefault();
      this.run(box.querySelector("#askContractReview"), note, async () => {
        const data = await this.post("/api/reviews", { trigger: "buyer", contract_code: id, reason: form.elements.reason.value.trim() }, "No review was opened.");
        UI.toast(data.joined ? `Added to open review ${data.task_id}.` : `Review opened as ${data.task_id}.`, "success");
        await this.marketPanel(box, id);
      });
    });
    box.querySelectorAll(".period-review-start").forEach((button) => button.addEventListener("click", () => this.run(button, note, async () => {
      const pre = await API.getJSON(`/api/reviews/${encodeURIComponent(button.dataset.task)}/period-rfq`).catch(() => ({ detail: "The review could not be read." }));
      if (!pre.lines) throw new Error(this.detailText(pre, "The review cannot start an RFQ."));
      const what = pre.lines.map((line) => `${line.item_code} ${formatQty(line.suggested_qty)}`).join(", ");
      if (!window.confirm(`Ask prices for ${UI.date(pre.period_from)} to ${UI.date(pre.period_to)} at ${pre.locations[0]}: ${what}? These are estimates, not a commitment. A buyer confirms sending.`)) return;
      const data = await this.post("/api/rfqs/period", {
        location_code: pre.locations[0], period_from: pre.period_from, period_to: pre.period_to,
        lines: pre.lines.map((line) => ({ item_code: line.item_code, qty: line.suggested_qty })), review_task_id: Number(button.dataset.task),
      }, "No RFQ was made.");
      UI.toast("Period RFQ drafted. Confirm sending on the RFQ page.", "success");
      window.location.hash = `#/rfqs/${encodeURIComponent(data.rfq_no)}`;
    })));
  },

  uploadReportHtml(report) {
    const changed = report.changed || [];
    const rejected = report.rejected || [];
    return `Loaded ${this.esc(report.loaded)} unverified, ${this.esc(report.skipped)} loaded before${changed.length ? `, ${this.esc(plural(changed.length, "row"))} already loaded with another price (not applied: lines ${changed.map((row) => this.esc(row.line)).join(", ")})` : ""}.${rejected.length ? `<ul class="u-list u-warning u-mt-2">${rejected.map((row) => `<li>Line ${this.esc(row.line)}: ${this.esc(row.reason)}</li>`).join("")}</ul>` : ""}`;
  },
};
