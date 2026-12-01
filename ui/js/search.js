/**
 * Top-bar search for document numbers and suppliers.
 */
const Search = {
  init() {
    this.input = document.getElementById("searchInput");
    this.results = document.getElementById("searchResults");
    this.filter = UI.bindSearch(this.input, (query) => {
      if (query) return this.run(query);
      this.request = null;
      this.close();
    });

    this.input.addEventListener("keydown", async (event) => {
      if (event.key === "Escape") {
        this.filter.cancel();
        this.close();
      }
      if (event.key === "Enter" && this.input.value.trim()) {
        event.preventDefault();
        this.filter.cancel();
        if (await this.run(this.input.value.trim())) this.results.querySelector("a")?.click();
      }
    });

    document.addEventListener("click", (e) => {
      if (!document.getElementById("searchBox").contains(e.target)) this.close();
    });
  },

  async run(q) {
    const turn = this.turn = (this.turn || 0) + 1;
    const actor = Auth.me;
    if (this.request?.query !== q || this.request.actor !== actor) {
      this.request = { query: q, actor, result: API.search(q) };
    }
    const request = this.request;
    try {
      const rows = await request.result;
      if (this.turn === turn && this.input.value.trim() === q && Auth.me === actor) {
        this.render(rows);
        return true;
      }
    } catch {
      if (this.request === request) this.request = null;
      if (this.turn === turn) this.close();
    }
    return false;
  },

  render(rows) {
    if (!rows.length) {
      this.results.innerHTML = `<div class="search-result-item"><span>No matches</span></div>`;
      this.results.classList.add("open");
      return;
    }
    const routeFor = {
      track: "track", vendor: "vendors", rfq: "rfqs",
      requisition: "requisitions", purchase_order: "purchase-orders",
    };
    rows = rows.filter((r) => routeFor[r.type]); // a kind with no page of its own (an old auction) is not offered
    if (!rows.length) {
      this.results.innerHTML = `<div class="search-result-item"><span>No matches</span></div>`;
      this.results.classList.add("open");
      return;
    }
    this.results.innerHTML = "";
    rows.forEach((r) => {
      const item = document.createElement("a");
      item.className = "search-result-item";
      item.href = `#/${routeFor[r.type]}/${encodeURIComponent(r.id)}`;
      item.innerHTML = `<span>${r.type === "vendor" ? escapeHtml(r.label) : UI.documentText(r.label)}</span>
        <span class="type-badge">${r.type === "track" ? "Track" : r.type === "vendor" ? "Supplier" : ""}</span>`;
      item.addEventListener("click", () => {
        this.close();
        this.input.value = "";
        this.request = null;
        this.filter.sync();
      });
      this.results.appendChild(item);
    });
    this.results.classList.add("open");
  },

  close() {
    this.turn = (this.turn || 0) + 1;
    this.results.classList.remove("open");
    this.results.replaceChildren();
  },
};
