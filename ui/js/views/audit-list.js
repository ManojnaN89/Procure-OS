const AuditList = {
  base: "/api/admin",
  usd: new Intl.NumberFormat("en-IN", { style: "currency", currency: "USD", maximumFractionDigits: 6 }),

  money(value) {
    return value == null || value === "" ? "—" : this.usd.format(value);
  },

  words(value) {
    return TrailPageView.labelKey(value) || "—";
  },

  person(reference, name) {
    if (/^(?:agent|model):/.test(reference || "")) return this.words(reference.split(":").slice(1).join(" "));
    if (/^(?:service|system|rule)(?::|$)/i.test(reference || "")) return "System";
    return UI.person(String(reference ?? "").replace(/^user:/, ""), name, reference ? "User" : "—");
  },

  search(label, name, value) {
    return `<label>${escapeHtml(label)}<input type="search" name="${escapeHtml(name)}" value="${escapeHtml(value)}" autocomplete="off"></label>`;
  },

  mount(container, title, filters, { embedded = false } = {}) {
    if (!Auth.can("audit.view")) {
      container.innerHTML = UI.noAccess({ what: title.toLowerCase() });
      return null;
    }
    container.innerHTML = (embedded ? "" : ConfigUI.header(title, "", "AI activity")) +
      `<div class="u-stack"><form class="suite-filters suite-filter-fields" aria-label="Filters">${filters}</form>
        <div data-audit-results>${UI.skeletonRows(8, "Loading " + title.toLowerCase())}</div>
      </div>`;
    return { form: container.querySelector("form"), results: container.querySelector("[data-audit-results]") };
  },

  error(error, title) {
    return error?.status === 403 ? UI.noAccess({ what: title.toLowerCase() })
      : UI.errorState({ title: `${title} could not load`, text: error?.detail || "Reload to try again.", compact: true });
  },

  params(values) {
    return Object.fromEntries(Object.entries(values).map(([key, value]) => [key, String(value ?? "").trim() || null]));
  },

  options(rows, field, label, selected, all) {
    const keys = new Set(rows.map((row) => row[field]).filter(Boolean));
    if (selected) keys.add(selected);
    return [["", all], ...[...keys].map((key) => [key, label(key)]).sort((a, b) => a[1].localeCompare(b[1]))];
  },

  fill(select, options, selected) {
    select.replaceChildren(...options.map(([key, label]) => new Option(label, key, false, key === selected)));
  },

  record(value) {
    // a stock position is keyed "item@location": say it in words, never as the key
    const [item, place] = String(value || "").split("@");
    if (place) return escapeHtml(`${item} at ${UI.placeName(place)}`);
    const href = TrailPageView.recordLink(value);
    return UI.documentNumber(value || "—", { href });
  },

  section(title, value) {
    return `<details><summary>${escapeHtml(title)}</summary>${TrailPageView.evidenceList(value) || UI.recordEmpty("No values recorded.")}</details>`;
  },

  async preview(container, opener, { id, title, path, draw }) {
    const panel = UI.openPreview(container, { id, title, body: UI.skeletonRows(4, "Loading details") }, { opener });
    const body = panel.querySelector(".suite-side-body");
    try {
      const data = await API.getJSON(this.base + path);
      if (!panel.open) return;
      UI.refreshPanel(panel, { id, title, ...draw(data) });
      UI.enhanceTables(panel);
    } catch (error) {
      if (panel.isConnected) body.innerHTML = this.error(error, title);
    }
  },
};
