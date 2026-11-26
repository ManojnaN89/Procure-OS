/**
 * Contracts and the item price view. Price types are never merged: contract prices, quotes, last paid, history,
 * standard, budget and market evidence each keep their own section. All figures and allowed actions come from the API;
 * a price version changes only through the maker/checker endpoints, never through AI or a browser calculation.
 */
const PriceView = {
  async open(box, item, location) {
    if (!box) return;
    box.innerHTML = UI.loadingState(4, "Loading the prices of this item.");
    let price;
    try { price = await API.getJSON(`/api/items/${encodeURIComponent(item)}/prices${location ? `?location=${encodeURIComponent(location)}` : ""}`); }
    catch {
      if (document.body.contains(box)) box.innerHTML = UI.errorState({ title: "The prices could not load", text: "Reload the page to try again.", compact: true });
      return;
    }
    if (!document.body.contains(box)) return;
    const e = escapeHtml;
    const table = (heads, rows) => `<div class="table-wrap"><table class="data-table"><thead><tr>${heads.map((head) => `<th>${head}</th>`).join("")}</tr></thead><tbody>${rows.join("")}</tbody></table></div>`;
    const section = (title, body, sub = "") => `<div class="section-title">${title}</div>${sub ? `<p class="help">${sub}</p>` : ""}${body}`;
    const empty = (text) => `<p class="cell-muted">${text}</p>`;
    box.innerHTML = UI.card({
      title: `Prices of ${e(price.item.name)} (${e(price.item.code)})${price.location ? ` at ${e(price.location)}` : ""}`,
      sub: "Evidence only. No screen changes a price from a benchmark or an AI suggestion.",
      actions: '<button type="button" class="btn btn-sm" id="closePriceView">Close</button>',
      body: `${section("Contract prices in force here", price.contract_prices.length ? table(["Supplier", "Contract", "Version", "Where", "Price", "Market gap"], price.contract_prices.map((contract) => `<tr>
        <td>${e(contract.supplier)}</td><td>${e(contract.contract)}</td><td>${e(contract.version)}</td><td>${e(contract.where)}</td><td>${formatCurrency(contract.price)}</td>
        <td>${contract.market_gap.gap_inr !== null ? `${formatCurrency(contract.market_gap.gap_inr)} per unit (${e(contract.market_gap.gap_pct)}%), ${contract.market_gap.above_thresholds ? "above" : "below"} the thresholds` : e(contract.market_gap.why)}<div class="help">${e(contract.market_gap.rule)}</div></td>
      </tr>`)) : empty("No contract price applies here."), "The price in force is the active contract version. The market gap is evidence, not a replacement price.")}
      ${section("Confirmed quotes still valid", price.quotes.length ? table(["RFQ", "Supplier", "Price", "Valid until"], price.quotes.map((quote) => `<tr><td>${e(quote.rfq)}</td><td>${e(quote.supplier)}</td><td>${formatCurrency(quote.price)}</td><td>${quote.valid_until ? e(formatDate(quote.valid_until)) : "—"}</td></tr>`)) : empty("No valid quote."))}
      ${section("Last price paid", price.last_paid ? `<p>${formatCurrency(price.last_paid.price)} on ${e(price.last_paid.order)}${price.last_paid.date ? `, ${e(formatDate(price.last_paid.date))}` : ""}</p>` : empty("Never ordered."))}
      ${section("Prices paid, last twelve months", price.price_history.length ? table(["Month", "Orders", "Quantity", "Average", "Low", "High"], price.price_history.map((history) => `<tr><td>${e(history.month)}</td><td>${e(history.orders)}</td><td>${e(history.qty)}</td><td>${formatCurrency(history.avg_price)}</td><td>${formatCurrency(history.low)}</td><td>${formatCurrency(history.high)}</td></tr>`)) : empty("No orders in the last twelve months."))}
      ${section("Standard price", `<p>${price.standard_price ? formatCurrency(price.standard_price) : "Not set"}</p>`)}
      ${section("Budget or target price", `<p class="cell-muted">${e(price.budget_price || "Not set")}</p>`)}
      ${section("Market benchmarks", price.benchmarks.length ? table(["Date", "Price", "Unit", "Region", "Source", "Status", "Counts"], price.benchmarks.map((benchmark) => `<tr><td>${e(formatDate(benchmark.effective_date))}</td><td>${formatCurrency(benchmark.price)}</td><td>${e(benchmark.uom)}</td><td>${e(benchmark.region_name)}</td><td>${e(benchmark.source_name)}</td><td>${e(benchmark.status)}</td><td>${benchmark.counts ? "Yes" : `No: ${e(benchmark.why)}`}</td></tr>`)) : empty("No benchmark on file."), "Benchmarks are evidence only and never set an estimate, contract price or order price.")}`,
    });
    box.querySelector("#closePriceView").addEventListener("click", () => { box.innerHTML = ""; });
  },
};

const ContractsView = {
  tab: "contracts",
  forming: false,

  esc(value) {
    return String(value ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[c]);
  },

  may(permission) {
    return typeof Auth !== "undefined" && typeof Auth.can === "function" && Auth.can(permission);
  },

  statusPill(status) {
    const tones = { active: "done", draft: "waiting", expired: "blocked", closed: "muted", cancelled: "blocked" };
    const words = { active: "Active", draft: "Draft", expired: "Expired", closed: "Closed", cancelled: "Cancelled" };
    const key = String(status || "draft").toLowerCase();
    return UI.pill(words[key] || this.esc(key), tones[key] || "draft");
  },

  async render(container, params) {
    await Labels.load();
    if (params && params.id) return this.detail(container, masterCode(params.id));
    return this.list(container);
  },

  async list(container) {
    this.forming = false;
    const market = this.may("price.view") && this.tab === "market";
    container.innerHTML = `
      <div class="page-header page-header-row">
        <div><h1>Contracts</h1><p>Rate contracts, agreed terms, price versions and the room left under each ceiling</p></div>
        ${!market && this.may("contract.manage") ? '<div class="page-actions"><button type="button" class="btn btn-primary" id="newContractBtn"><i class="ti ti-plus" aria-hidden="true"></i>Store contract</button></div>' : ""}
      </div>
      <div class="tabs" id="contractTabs" role="tablist" aria-label="Contract views">
        <button type="button" class="tab${market ? "" : " active"}" data-tab="contracts" role="tab" aria-selected="${!market}">Contracts</button>
        ${this.may("price.view") ? '<button type="button" class="tab" data-tab="market" role="tab" aria-selected="' + market + '">Market prices</button>' : ""}
      </div>
      <div id="contractForm"></div>
      <div class="table-wrap" id="tableWrap">${UI.loadingState(5, market ? "Loading market prices." : "Loading contracts.")}</div>`;
    container.querySelectorAll("#contractTabs .tab").forEach((tab) => tab.addEventListener("click", () => { this.tab = tab.dataset.tab; this.list(container); }));
    if (market) return this.market(document.getElementById("tableWrap"));
    const add = document.getElementById("newContractBtn");
    if (add) add.addEventListener("click", () => this.onboarding(document.getElementById("contractForm")));
    await this.loadList();
  },

  async loadList() {
    const wrap = document.getElementById("tableWrap");
    if (!wrap) return;
    let rows;
    try { rows = await API.listContracts(); } catch { wrap.innerHTML = UI.errorState({ title: "Contracts could not load", text: "Reload the page to try again." }); return; }
    if (!document.body.contains(wrap)) return;
    if (!rows.length) {
      wrap.innerHTML = UI.emptyState({ title: "No contracts on file yet", text: "Store the agreed terms as a draft, add its prices, then have an authorised person activate it.", next: this.may("contract.manage") ? "use Store contract above." : "", icon: "ti-file-invoice" });
      return;
    }
    wrap.innerHTML = `<table class="data-table"><thead><tr><th>Contract</th><th>Supplier</th><th>Status</th><th>Ceiling</th><th>Used</th><th>Room left</th><th>Ends</th></tr></thead><tbody>
      ${rows.map((contract) => `<tr data-id="${this.esc(contract.id)}">
        <td><a class="doc-no" href="#/contracts/${encodeURIComponent(contract.id)}">${this.esc(contract.title)}</a></td>
        <td>${contract.vendor ? this.esc(contract.vendor.name) : "—"}</td>
        <td>${this.statusPill(contract.status)}</td>
        <td>${contract.value ? formatCurrency(contract.value) : "—"}</td>
        <td>${formatCurrency(contract.used)}${contract.pct_used !== null ? `<div class="help">${this.esc(contract.pct_used)}% of the ceiling</div>` : ""}</td>
        <td>${contract.remaining ? formatCurrency(contract.remaining) : "—"}</td>
        <td>${contract.end_date ? this.esc(formatDate(contract.end_date)) : "—"}</td>
      </tr>`).join("")}</tbody></table>`;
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
      title: "Store a contract",
      sub: "Saved as a draft. An authorised person activates it after the terms and prices are checked.",
      body: `<form id="contractCreateForm" class="form-grid">
        <label>Supplier<select name="supplier_code" required>${active.map((supplier) => `<option value="${this.esc(supplier.id)}">${this.esc(supplier.name)}</option>`).join("")}</select></label>
        <label>Contract type<select name="type"><option value="rate_contract">Rate contract</option><option value="framework">Framework agreement</option><option value="service_contract">Service contract</option></select></label>
        <label>Valid from<input type="date" name="valid_from" required></label>
        <label>Valid to<input type="date" name="valid_to"></label>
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
    box.querySelector("#contractCreateForm").addEventListener("submit", async (event) => {
      event.preventDefault();
      const form = event.currentTarget;
      const note = box.querySelector("#contractCreateNote");
      const data = Object.fromEntries(new FormData(form).entries());
      const result = await API.postJSON("/api/contracts", data).catch(() => ({ ok: false, data: { detail: "The server could not be reached. Nothing was stored." } }));
      if (!result.ok) { note.textContent = result.data.detail || "The contract was not stored."; return; }
      this.forming = false;
      UI.toast("Contract stored as a draft. Add its prices next.", "success");
      window.location.hash = `#/contracts/${encodeURIComponent(result.data.id)}`;
    });
  },

  async market(wrap) {
    let data;
    try { data = await API.getJSON("/api/benchmarks"); }
    catch { wrap.innerHTML = UI.errorState({ title: "Market prices could not load", text: "Reload the page to try again." }); return; }
    if (!document.body.contains(wrap)) return;
    const e = this.esc;
    const tones = { verified: "done", unverified: "waiting", rejected: "blocked" };
    const kinds = [["index", "Index"], ["price_list", "Price list"], ["market_survey", "Market survey"], ["other", "Other"]];
    const rows = data.benchmarks.map((benchmark) => `<tr>
      <td>${e(benchmark.item_name || benchmark.item_code)}<div class="cell-muted doc-no">${e(benchmark.item_code)}</div></td>
      <td>${formatCurrency(benchmark.price)}</td><td>${e(benchmark.uom)}</td><td>${e(formatDate(benchmark.effective_date))}</td><td>${e(benchmark.region_name)}</td>
      <td>${e(benchmark.source_name)}<div class="help">${e(String(benchmark.source_kind).replace(/_/g, " "))}${benchmark.source_ref ? ` · ${e(benchmark.source_ref)}` : ""}</div></td>
      <td>${UI.pill(e(benchmark.status), tones[benchmark.status] || "draft")}${benchmark.rejected_reason ? `<div class="help">${e(benchmark.rejected_reason)}</div>` : ""}${benchmark.verified_by && benchmark.status === "verified" ? `<div class="help">By ${e(benchmark.verified_by)}</div>` : ""}
        ${data.can_verify && benchmark.status === "unverified" ? `<div class="btn-row" style="margin-top:var(--space-1);"><button type="button" class="btn btn-sm benchmark-verify" data-id="${benchmark.id}">Verify</button><button type="button" class="btn btn-sm benchmark-reject" data-id="${benchmark.id}">Reject</button></div><div id="benchmarkReject-${benchmark.id}" hidden><label class="field"><span>Reason for rejection</span><input class="benchmark-reason" data-id="${benchmark.id}"></label><button type="button" class="btn btn-sm benchmark-reject-send" data-id="${benchmark.id}">Reject benchmark</button></div>` : ""}</td>
      <td>${e(plural(benchmark.age_days, "day"))}</td><td>${benchmark.counts ? "Yes" : `No: ${e(benchmark.why)}`}</td>
    </tr>`).join("");
    wrap.innerHTML = `
      ${data.can_enter ? UI.card({ title: "Add a benchmark", sub: "A second person verifies it. It is evidence only.", body: `<form id="benchmarkAddForm" class="form-grid">
        <label>Item code<input name="item_code" required></label><label>Price before GST<input name="price" type="number" min="0" step="any" required></label><label>Unit<input name="uom" required></label>
        <label>Basis<select name="basis"><option value="delivered">Delivered</option><option value="ex_works">Ex works</option></select></label><label>Effective date<input name="effective_date" type="date" required></label><label>Region code<input name="region_code" placeholder="Empty: national"></label>
        <label>Source kind<select name="source_kind">${kinds.map(([value, label]) => `<option value="${value}">${label}</option>`).join("")}</select></label><label>Source name<input name="source_name" required></label><label>Source reference<input name="source_ref" placeholder="URL or document"></label><label>Note<input name="note"></label>
        <div class="form-actions"><button type="submit" class="btn btn-primary" id="addBenchmark">Add benchmark</button></div><span id="benchmarkNote" class="field-error" role="alert"></span>
      </form>` }) : ""}
      ${data.can_enter ? UI.card({ title: "Upload a sheet", body: `<div class="btn-row"><button type="button" class="btn" id="benchmarkTemplate">Download template</button><label class="btn">Choose sheet<input type="file" id="benchmarkFile" accept=".csv,.xlsx" hidden></label><button type="button" class="btn btn-primary" id="benchmarkUpload">Upload</button></div><div id="benchmarkUploadResult" role="status"></div>` }) : ""}
      ${data.benchmarks.length ? `<table class="data-table"><thead><tr><th>Item</th><th>Price</th><th>Unit</th><th>Effective</th><th>Region</th><th>Source</th><th>Status</th><th>Age</th><th>Counts</th></tr></thead><tbody>${rows}</tbody></table>` : UI.emptyState({ title: "No market prices on file", text: data.can_enter ? "Add one above or upload the template." : "A buyer or administrator enters market evidence.", icon: "ti-chart-line" })}`;
    const note = (text) => { const target = wrap.querySelector("#benchmarkNote"); if (target) target.textContent = text; };
    const add = wrap.querySelector("#benchmarkAddForm");
    if (add) add.addEventListener("submit", async (event) => {
      event.preventDefault();
      const result = await API.postJSON("/api/benchmarks", Object.fromEntries(new FormData(add).entries())).catch(() => ({ ok: false, data: { detail: "The server could not be reached." } }));
      if (!result.ok) { note(result.data.detail || "The benchmark was not added."); return; }
      UI.toast("Benchmark added. A second person verifies it.", "success");
      this.market(wrap);
    });
    const template = wrap.querySelector("#benchmarkTemplate");
    if (template) template.addEventListener("click", async () => {
      try {
        const response = await Auth.fetch(`${API.base}/api/benchmarks/template`);
        if (!response.ok) throw new Error("download failed");
        const url = URL.createObjectURL(await response.blob());
        const anchor = document.createElement("a"); anchor.href = url; anchor.download = "market_benchmark.csv"; anchor.click();
        setTimeout(() => URL.revokeObjectURL(url), 10000);
      } catch { UI.toast("The template could not be downloaded.", "danger"); }
    });
    const upload = wrap.querySelector("#benchmarkUpload");
    if (upload) upload.addEventListener("click", async () => {
      const file = wrap.querySelector("#benchmarkFile");
      const out = wrap.querySelector("#benchmarkUploadResult");
      if (!file.files.length) { out.textContent = "Choose a CSV or Excel sheet first."; return; }
      const form = new FormData(); form.append("file", file.files[0]);
      upload.disabled = true; out.textContent = "Uploading…";
      const result = await API.postForm("/api/benchmarks/upload", form).catch(() => ({ ok: false, data: { detail: "The server could not be reached." } }));
      upload.disabled = false;
      if (!result.ok) { out.textContent = result.data.detail || "The sheet was not loaded."; return; }
      this.uploadReport = result.data;
      await this.market(wrap);
      const again = wrap.querySelector("#benchmarkUploadResult");
      if (again) again.innerHTML = this.uploadReportHtml(result.data);
    });
    wrap.querySelectorAll(".benchmark-verify").forEach((button) => button.addEventListener("click", async () => {
      const result = await API.postJSON(`/api/benchmarks/${button.dataset.id}/verify`, { note: "" }).catch(() => ({ ok: false, data: { detail: "The server could not be reached." } }));
      if (!result.ok) { note(result.data.detail || "The benchmark was not verified."); return; }
      UI.toast("Benchmark verified.", "success"); this.market(wrap);
    }));
    wrap.querySelectorAll(".benchmark-reject").forEach((button) => button.addEventListener("click", () => {
      const form = wrap.querySelector(`#benchmarkReject-${button.dataset.id}`); form.hidden = !form.hidden;
      if (!form.hidden) form.querySelector("input").focus();
    }));
    wrap.querySelectorAll(".benchmark-reject-send").forEach((button) => button.addEventListener("click", async () => {
      const reason = wrap.querySelector(`.benchmark-reason[data-id="${button.dataset.id}"]`).value.trim();
      if (!reason) { note("A reason is needed to reject a benchmark."); return; }
      const result = await API.postJSON(`/api/benchmarks/${button.dataset.id}/reject`, { reason }).catch(() => ({ ok: false, data: { detail: "The server could not be reached." } }));
      if (!result.ok) { note(result.data.detail || "The benchmark was not rejected."); return; }
      UI.toast("Benchmark rejected.", "success"); this.market(wrap);
    }));
  },

  async detail(container, id) {
    container.innerHTML = `<div class="page-header">${UI.backLink("#/contracts", "Contracts")}<h1>Contract ${this.esc(id)}</h1></div>${UI.loadingState(5, "Loading this contract.")}`;
    let contract;
    try { contract = await API.getContract(id); }
    catch {
      container.innerHTML = `<div class="page-header">${UI.backLink("#/contracts", "Contracts")}<h1>Contract ${this.esc(id)}</h1></div>${UI.errorState({ title: "This contract could not load", text: "It may not be in the contract master, or the code in the address is not right.", action: '<a class="btn" href="#/contracts">Back to contracts</a>' })}`;
      return;
    }
    if (!document.body.contains(container)) return;
    if (contract.error) {
      container.innerHTML = `<div class="page-header">${UI.backLink("#/contracts", "Contracts")}<h1>Contract ${this.esc(id)}</h1></div>${UI.errorState({ title: "This contract could not load", text: contract.error, action: '<a class="btn" href="#/contracts">Back to contracts</a>' })}`;
      return;
    }
    container.innerHTML = `
      <div class="page-header">
        ${UI.backLink("#/contracts", "Contracts")}
        <h1>${this.esc(contract.title)}</h1>
        <p>${contract.vendor ? this.esc(contract.vendor.name) : "—"} · ${this.statusPill(contract.status)}</p>
      </div>
      <div class="doc-layout">
        <div class="doc-main">
          <div id="contractPrices"></div>
          <div id="contractDecision"></div>
          <div id="contractOrders"></div>
          <div id="contractMarket"></div>
          <div id="contractTerms"></div>
        </div>
        <div class="doc-side">
          <div id="contractUsage"></div>
          <div id="contractTerm"></div>
        </div>
      </div>`;
    this.priceList(document.getElementById("contractPrices"), id, contract);
    this.decision(document.getElementById("contractDecision"), id, contract);
    this.orderHistory(document.getElementById("contractOrders"), contract);
    this.term(document.getElementById("contractTerm"), contract);
    this.usage(document.getElementById("contractUsage"), contract);
    const terms = document.getElementById("contractTerms");
    terms.innerHTML = UI.card({ title: "Agreed terms", body: `<p style="white-space:pre-wrap;margin:0;">${this.esc(contract.terms || "No terms recorded.")}</p>` });
    if (contract.status === "active" && this.may("price.view")) this.marketPanel(document.getElementById("contractMarket"), id);
  },

  priceList(box, id, contract) {
    if (!box) return;
    const rows = (contract.prices || []).map((price) => `<tr>
      <td><a href="#/items/${encodeURIComponent(price.item_code)}">${this.esc(price.name || price.item_code)}</a><div class="cell-muted doc-no">${this.esc(price.item_code)}</div></td>
      <td>${this.esc(price.where || "everywhere")}</td><td>${this.esc(price.uom || "—")}</td><td>${this.esc(price.min_qty ?? "—")}</td>
      <td>${formatCurrency(price.price)}</td><td>${price.valid_from ? this.esc(formatDate(price.valid_from)) : "—"} → ${price.valid_to ? this.esc(formatDate(price.valid_to)) : "—"}</td>
      <td>${this.esc(price.version)} ${price.status === "draft" ? UI.pill("Draft", "waiting") : price.status === "active" ? UI.pill("In force", "done") : this.esc(price.status)}</td>
      ${this.may("price.view") ? `<td><button type="button" class="btn btn-sm contract-price-view" data-item="${this.esc(price.item_code)}" data-location="${this.esc(price.location_code || "")}">Price view</button></td>` : ""}
    </tr>`).join("");
    const regions = contract.regions || [];
    const places = regions.flatMap((region) => [[`r:${region.code}`, `${region.name} (region)`], ...(region.locations || []).map((location) => [`l:${location.code}`, location.name])]);
    box.innerHTML = UI.card({
      title: "Price list",
      sub: contract.status === "active" ? "A new price is a draft of the next version and is used only after another person activates it." : "Prices on a draft contract become part of its first version.",
      body: `${rows ? `<div class="table-wrap"><table class="data-table"><thead><tr><th>Item</th><th>Where</th><th>Unit</th><th>From quantity</th><th>Price</th><th>Valid</th><th>Version</th>${this.may("price.view") ? "<th></th>" : ""}</tr></thead><tbody>${rows}</tbody></table></div>` : '<p class="cell-muted">No prices yet.</p>'}
        ${contract.version_waiting ? UI.callout("warning", `Version ${this.esc(contract.draft_version)} is waiting`, "A person other than the one who entered it activates the version.") : ""}
        ${contract.can_manage ? `<form id="contractPriceForm" class="form-grid" style="margin-top:var(--space-3);">
          <label>Item code<input name="item_code" required></label><label>Unit<input name="uom"></label><label>Price before GST<input name="price" type="number" min="0" step="any" required></label>
          <label>From quantity<input name="min_qty" type="number" min="0" step="any"></label><label>Lead time (days)<input name="lead_days" type="number" min="0"></label>
          <label>Valid from<input name="valid_from" type="date"></label><label>Valid to<input name="valid_to" type="date"></label>
          <label>Where it applies<select name="where"><option value="">Everywhere</option>${places.map(([value, label]) => `<option value="${this.esc(value)}">${this.esc(label)}</option>`).join("")}</select></label>
          <div class="form-actions"><button type="submit" class="btn btn-primary" id="addContractPrice">${contract.status === "active" ? "Add a draft price" : "Add a price"}</button></div><span id="contractPriceNote" class="field-error" role="alert"></span>
        </form>` : ""}
        <div id="contractPriceView"></div>`,
    });
    box.querySelectorAll(".contract-price-view").forEach((button) => button.addEventListener("click", () => PriceView.open(document.getElementById("contractPriceView"), button.dataset.item, button.dataset.location || null)));
    const form = box.querySelector("#contractPriceForm");
    if (form) form.addEventListener("submit", async (event) => {
      event.preventDefault();
      const data = Object.fromEntries(new FormData(form).entries());
      const where = data.where || ""; delete data.where;
      data.location_code = where.startsWith("l:") ? where.slice(2) : null;
      data.region_code = where.startsWith("r:") ? where.slice(2) : null;
      const note = box.querySelector("#contractPriceNote");
      const result = await API.postJSON(`/api/contracts/${encodeURIComponent(id)}/prices`, data).catch(() => ({ ok: false, data: { detail: "The server could not be reached." } }));
      if (!result.ok) { note.textContent = result.data.detail || "The price was not added."; return; }
      UI.toast(contract.status === "active" ? "Draft price added. Submit the version for activation." : "Price added.", "success");
      this.detail(document.getElementById("appContent"), id);
    });
  },

  decision(box, id, contract) {
    if (!box) return;
    const versionActions = [];
    if (contract.can_submit_version) versionActions.push(["submit", "Send version for activation", "btn-primary"]);
    if (contract.can_activate_version) versionActions.push(["activate", "Activate version", "btn-primary"], ["reject", "Reject version", "btn"]);
    if (contract.can_manage && contract.status === "active" && contract.draft_version) versionActions.push(["withdraw", "Withdraw draft", "btn"]);
    const activate = contract.can_activate ? `<button type="button" class="btn btn-primary" id="activateContract">Activate contract</button>` : "";
    if (!activate && !versionActions.length) { box.innerHTML = contract.activation_refused ? UI.callout("warning", "Activation is not available", this.esc(contract.activation_refused)) : ""; return; }
    const needsReason = (action) => action === "reject" || action === "withdraw";
    box.innerHTML = UI.card({
      title: "Contract decision",
      body: `${contract.activation_refused ? UI.callout("warning", "Why activation is refused", this.esc(contract.activation_refused)) : ""}
        ${UI.decisionBar({
          label: "Contract decision",
          note: activate ? "Activation checks the supplier evidence and award steps. Nothing changes before it succeeds." : "The maker submits the price version; another authorised person activates or rejects it.",
          fields: `<label class="field" for="contractDecisionReason"><span>Reason or activation note</span><input id="contractDecisionReason" placeholder="Needed to reject or withdraw"></label>`,
          actions: `${activate}${versionActions.map(([action, label, cls], index) => `<button type="button" class="btn ${cls === "btn-primary" && !activate && index === 0 ? "btn-primary" : cls}" data-contract-action="${action}">${label}${contract.draft_version ? ` ${this.esc(contract.draft_version)}` : ""}</button>`).join("")}`,
        })}<div id="contractDecisionNote" class="field-error" role="alert"></div>`,
    });
    const note = (text) => { box.querySelector("#contractDecisionNote").textContent = text; };
    const activateButton = box.querySelector("#activateContract");
    if (activateButton) activateButton.addEventListener("click", async () => {
      activateButton.disabled = true;
      const result = await API.postJSON(`/api/contracts/${encodeURIComponent(id)}/activate`, {}).catch(() => ({ ok: false, data: { detail: "The server could not be reached." } }));
      if (!result.ok) { note(result.data.detail || "The contract was not activated."); activateButton.disabled = false; return; }
      UI.toast("Contract activated.", "success"); this.detail(document.getElementById("appContent"), id);
    });
    box.querySelectorAll("[data-contract-action]").forEach((button) => button.addEventListener("click", async () => {
      const action = button.dataset.contractAction;
      const reason = box.querySelector("#contractDecisionReason").value.trim();
      if (needsReason(action) && !reason) { note("A reason is needed to reject or withdraw a version."); return; }
      button.disabled = true;
      const result = await API.postJSON(`/api/contracts/${encodeURIComponent(id)}/versions/${action}`, action === "submit" ? {} : { reason, note: reason }).catch(() => ({ ok: false, data: { detail: "The server could not be reached." } }));
      if (!result.ok) { note(result.data.detail || "That did not work."); button.disabled = false; return; }
      UI.toast(action === "submit" ? "Version sent for activation." : action === "activate" ? "Version activated." : action === "reject" ? "Version rejected." : "Draft withdrawn.", "success");
      this.detail(document.getElementById("appContent"), id);
    }));
  },

  orderHistory(box, contract) {
    if (!box) return;
    const orders = contract.orders || [];
    box.innerHTML = UI.card({
      title: "Ordered against this contract",
      body: orders.length ? `<div class="table-wrap"><table class="data-table"><thead><tr><th>Order</th><th>Placed</th><th>Status</th><th>Before tax</th></tr></thead><tbody>${orders.map((order) => `<tr><td><a class="doc-no" href="#/purchase-orders/${encodeURIComponent(order.id)}">${this.esc(order.id)}</a></td><td>${order.created_at ? this.esc(formatDate(order.created_at)) : "—"}</td><td>${statusBadge(order.status)}</td><td>${formatCurrency(order.amount)}</td></tr>`).join("")}</tbody></table></div>` : '<p class="cell-muted">No orders yet.</p>',
    });
  },

  usage(box, contract) {
    if (!box) return;
    const pct = contract.pct_used === null || contract.pct_used === undefined ? null : Math.max(0, Math.min(100, Number(contract.pct_used)));
    box.innerHTML = UI.card({
      title: "Ceiling and room left",
      body: `<div class="stat-grid" style="margin-bottom:var(--space-3);">
        ${UI.kpi({ label: "Used before tax", value: formatCurrency(contract.used) })}
        ${UI.kpi({ label: "Room left", value: contract.remaining ? formatCurrency(contract.remaining) : "—", tone: pct !== null && pct >= 90 ? "danger" : "" })}
      </div>${contract.value ? `<div class="meter${pct !== null && pct >= 90 ? " is-danger" : ""}" role="img" aria-label="${this.esc(`${contract.pct_used}% of the contract ceiling used`)}"><span style="width:${pct}%"></span></div><p class="help">${formatCurrency(contract.used)} of ${formatCurrency(contract.value)} (${this.esc(contract.pct_used)}%).</p>` : '<p class="help">No ceiling is recorded for this contract.</p>'}`,
    });
  },

  term(box, contract) {
    if (!box) return;
    let acceptance = "Not an award contract.";
    if (contract.source_rfq) {
      acceptance = contract.supplier_declined_at ? `Declined${contract.decline_reason ? `: ${this.esc(contract.decline_reason)}` : ""}` : contract.supplier_accepted_at ? `Accepted by ${this.esc(contract.supplier_accepted_by)} on ${this.esc(formatDate(contract.supplier_accepted_at))}` : "Waiting for the supplier to accept.";
    }
    box.innerHTML = UI.card({
      title: "Term and acceptance",
      body: `${UI.facts([
        ["Valid from", contract.start_date ? this.esc(formatDate(contract.start_date)) : "—"],
        ["Valid to", contract.end_date ? this.esc(formatDate(contract.end_date)) : "—"],
        ["Supplier acceptance", acceptance],
        ...(contract.source_rfq ? [["Source award", `<a href="#/rfqs/${encodeURIComponent(contract.source_rfq)}">${this.esc(contract.source_rfq)}</a>`]] : []),
      ])}<p class="help">There is no renewal endpoint yet. To renew, store a new contract with the new dates and prices.</p><a class="btn btn-sm" href="#/contracts">Back to contracts</a>`,
    });
  },

  async marketPanel(box, id) {
    if (!box) return;
    box.innerHTML = UI.card({ title: "Market evidence", body: UI.loadingState(3, "Loading market evidence.") });
    let market;
    try { market = await API.getJSON(`/api/contracts/${encodeURIComponent(id)}/market`); }
    catch { if (document.body.contains(box)) box.innerHTML = UI.card({ title: "Market evidence", body: UI.errorState({ title: "Market evidence could not load", text: "The contract remains valid. Reload to try this panel again.", compact: true }) }); return; }
    if (!document.body.contains(box)) return;
    const e = this.esc;
    const canReview = this.may("rfq.create");
    const rows = (market.prices || []).map((price) => `<tr>
      <td>${e(price.item_code)}</td><td>${e(price.where)}</td><td>${formatCurrency(price.contract_price)} / ${e(price.uom)}</td>
      <td>${price.latest_benchmark ? `${formatCurrency(price.latest_benchmark.price)} / ${e(price.latest_benchmark.uom)}<div class="help">${e(formatDate(price.latest_benchmark.effective_date))} · ${e(price.latest_benchmark.source_name)}</div>` : '<span class="cell-muted">None counts</span>'}</td>
      <td>${price.gap_inr !== null ? `${formatCurrency(price.gap_inr)} (${e(price.gap_pct)}%)${price.saving !== null ? `<div class="help">Saving ${formatCurrency(price.saving)} on ${e(price.relevant_qty)}</div>` : ""}` : "—"}</td>
      <td>${price.above_thresholds ? UI.pill("Above", "waiting") : UI.pill("Below", "done")}<div class="help">${e(price.why)} · ${e(UI.ruleWords(price.rule))}</div></td>
      <td>${price.review ? `Open (${e(String(price.review.trigger).replace(/_/g, " "))})` : "—"}</td>
    </tr>`).join("");
    const reviews = market.reviews || [];
    box.innerHTML = UI.card({
      title: "Market evidence",
      sub: "A benchmark never changes this contract's price. The contract stays valid during a review.",
      body: `${rows ? `<div class="table-wrap"><table class="data-table"><thead><tr><th>Item</th><th>Where</th><th>Contract</th><th>Latest counting benchmark</th><th>Gap</th><th>Thresholds</th><th>Review</th></tr></thead><tbody>${rows}</tbody></table></div>` : '<p class="cell-muted">No price is in force today.</p>'}
        ${reviews.length ? `<div class="section-title">Open reviews</div>${reviews.map((review) => `<div class="panel" style="margin-bottom:var(--space-2);"><strong>${e(review.title)}</strong>${review.note ? `<div class="help">${e(review.note.ai_note || review.note.summary)}${review.note.ai_note ? " · wording checked against the figures" : ""}</div>` : ""}${canReview ? `<button type="button" class="btn btn-sm period-review-start" data-task="${review.task_id}" style="margin-top:var(--space-2);">Start a period RFQ</button>` : ""}</div>`).join("")}` : ""}
        ${canReview ? `<form id="contractReviewForm" class="form-grid" style="margin-top:var(--space-3);"><label>Why a review?<input name="reason" required></label><div class="form-actions"><button type="submit" class="btn" id="askContractReview">Ask for a review</button></div><span id="contractReviewNote" class="field-error" role="alert"></span></form>` : UI.callout("info", "Read only", "A buyer can ask for a strategic review or start a period RFQ.")}`,
    });
    const note = (text) => { const target = box.querySelector("#contractReviewNote"); if (target) target.textContent = text; };
    const form = box.querySelector("#contractReviewForm");
    if (form) form.addEventListener("submit", async (event) => {
      event.preventDefault();
      const result = await API.postJSON("/api/reviews", { trigger: "buyer", contract_code: id, reason: form.elements.reason.value.trim() }).catch(() => ({ ok: false, data: { detail: "The server could not be reached." } }));
      if (!result.ok) { note(result.data.detail || "No review was opened."); return; }
      UI.toast(result.data.joined ? `Added to open review ${result.data.task_id}.` : `Review opened as ${result.data.task_id}.`, "success");
      this.marketPanel(box, id);
    });
    box.querySelectorAll(".period-review-start").forEach((button) => button.addEventListener("click", async () => {
      const pre = await API.getJSON(`/api/reviews/${encodeURIComponent(button.dataset.task)}/period-rfq`).catch(() => ({ detail: "The review could not be read." }));
      if (!pre.lines) { note(pre.detail || "The review cannot start an RFQ."); return; }
      const what = pre.lines.map((line) => `${line.item_code} ${line.suggested_qty}`).join(", ");
      if (!window.confirm(`Ask prices for ${pre.period_from} to ${pre.period_to} at ${pre.locations[0]}: ${what}? These are estimates, not a commitment. A buyer confirms sending.`)) return;
      const result = await API.postJSON("/api/rfqs/period", {
        location_code: pre.locations[0], period_from: pre.period_from, period_to: pre.period_to,
        lines: pre.lines.map((line) => ({ item_code: line.item_code, qty: line.suggested_qty })), review_task_id: Number(button.dataset.task),
      }).catch(() => ({ ok: false, data: { detail: "The server could not be reached." } }));
      if (!result.ok) { note(result.data.detail || "No RFQ was made."); return; }
      UI.toast("Period RFQ drafted. Confirm sending on the RFQ page.", "success");
      window.location.hash = `#/rfqs/${encodeURIComponent(result.data.rfq_no)}`;
    }));
  },

  uploadReportHtml(report) {
    const changed = report.changed || [];
    const rejected = report.rejected || [];
    return `Loaded ${this.esc(report.loaded)} unverified, ${this.esc(report.skipped)} loaded before${changed.length ? `, ${this.esc(plural(changed.length, "row"))} already loaded with another price (not applied: lines ${changed.map((row) => this.esc(row.line)).join(", ")})` : ""}.${rejected.length ? `<ul style="padding-left:18px;color:var(--color-warning-text);">${rejected.map((row) => `<li>Line ${this.esc(row.line)}: ${this.esc(row.reason)}</li>`).join("")}</ul>` : ""}`;
  },
};
