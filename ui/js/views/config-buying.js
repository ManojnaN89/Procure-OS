/* Company buying rules and scope overrides. All decisions remain with the backend. */
const ConfigurationBuyingView = (() => {
  const F = ConfigRuleForm;
  const { esc, button, grid, input, select, table, nullable } = F;
  const base = "/api/setup/";
  const weights = { price: "Price", delivery: "Delivery", quality: "Quality", payment_terms: "Payment terms" };
  const weightFields = Object.keys(weights).map((key) => `weight_${key}`);
  const units = { inr: "₹", pct: "%", days: "days" };
  const labels = {
    two_quotes_from: "Two quotes from", three_quotes_above: "Three quotes above", reorder_below: "Reorder below",
    reorder_within_days: "Last purchase within", reorder_on_time_pct: "Minimum on-time delivery",
    reorder_price_pct: "Maximum price change", agree_above: "Single-source approval above", window_days: "Combined spend window",
    gap_pct: "Contract price gap", gap_inr_per_unit: "Price gap per unit", min_saving_inr: "Minimum saving",
    evidence_max_age_days: "Maximum benchmark age", min_sources: "Minimum sources", expiry_review_days: "Review before expiry",
    enabled: "Forward buying", min_gap_pct: "Price below trend", min_trend_months: "Minimum trend months",
    max_cover_months: "Maximum cover months", holding_cost_pct_month: "Monthly holding cost",
    min_net_saving_inr: "Minimum net saving", shelf_life_months: "Shelf life (months)", storage_max_qty: "Maximum stock",
  };
  const flags = [["true", "On"], ["false", "Off"]];
  const yesNo = [["true", "Yes"], ["false", "No"]];
  const show = (kind, value) => {
    if (value == null || value === "") return "—";
    if (kind === "inr") return F.money(value);
    if (kind === "pct") return `${value}%`;
    if (kind === "days") return `${value} ${String(value) === "1" ? "day" : "days"}`;
    if (kind === "bool") return String(value) === "true" ? "On" : "Off";
    return String(value);
  };
  const heading = (field) => labels[field.key] || field.label;
  const versionTitle = (row) => row.in_force ? "In force" : row.never_used ? "Superseded" :
    row.effective_from > businessToday() ? "Scheduled" : "Earlier";

  function thresholds(row, data) {
    return data.fields.filter(({ key }) => row.values[key] != null).map((field) => [heading(field), show(field.kind, row.values[field.key])]);
  }

  function thresholdFields(data, row, scoped) {
    const company = data.versions.find((entry) => !entry.category && !entry.scope?.category &&
      !entry.scope?.item && !entry.scope?.location && entry.in_force);
    return grid(data.fields.map((field) => {
      const value = row?.values[field.key] ?? "";
      const title = `${heading(field)}${units[field.kind] ? ` (${units[field.kind]})` : ""}`;
      const help = scoped && company?.values[field.key] != null ? `Company · ${show(field.kind, company.values[field.key])}` : "";
      if (field.kind === "bool") return select(field.key, title, [["", "Inherit"], ...flags], value);
      return input(field.key, title, value, { kind: field.kind, required: !scoped, placeholder: scoped ? "Inherit" : "", help });
    }).join(""));
  }

  function thresholdValues(data, values) {
    return Object.fromEntries(data.fields.filter(({ key }) => values[key] !== "").map(({ key }) => [key, values[key]]));
  }

  function tieBreak(data, list) {
    return list.map((key) => data.tie_breaks[key] || F.words(key)).join(" → ") || "No tie-break";
  }

  function weightTotal(values) {
    // Use the entered decimal precision so an exact 100 stays exact.
    const parts = values.map((value) => /^(\d+)(?:\.(\d+))?$/.exec(value));
    if (parts.some((part) => !part)) return "";
    const places = Math.max(...parts.map(([, , fraction = ""]) => fraction.length));
    const total = parts.reduce((sum, [, whole, fraction = ""]) =>
      sum + BigInt(whole + fraction.padEnd(places, "0")), 0n);
    const scale = 10n ** BigInt(places);
    const fraction = String(total % scale).padStart(places, "0").replace(/0+$/, "");
    return String(total / scale) + (fraction ? `.${fraction}` : "");
  }

  const rules = [
    { key: "buying-route", title: "Buying route", scope: "category", describe: thresholds,
      fields: thresholdFields, payload: (v, data, scope) => ({ category: nullable(scope.category), values: thresholdValues(data, v) }) },
    { key: "supplier-selection", title: "Supplier selection",
      describe: (row, data) => [
        ["Compare by", data.methods[row.method] || F.words(row.method)],
        ...Object.entries(weights).map(([key, label]) => [`${label} weight`, show("pct", row.weights[key])]),
        ["Tie-break", tieBreak(data, row.tie_break)], ["GST in cost", row.input_credit ? "GST credit claimed" : "GST included"],
        ["Split only if it saves", show("pct", row.split_min_saving_pct)], ["Most suppliers in an award", String(row.max_suppliers)],
      ],
      fields(data, row) {
        const keys = Object.keys(data.tie_breaks);
        const orders = [[], ...keys.map((key) => [key]), keys, [...keys].reverse(), row?.tie_break || []];
        const choices = [...new Map(orders.map((order) => [order.join(","), tieBreak(data, order)])).entries()];
        return grid(select("method", "Compare by", Object.entries(data.methods), row?.method || "total_cost") +
          Object.entries(weights).map(([key, name]) => input(`weight_${key}`, `${name} weight (%)`, row?.weights[key], {
            kind: "pct", required: true,
          })).join("") + select("tie_break", "Tie-break order", choices, (row?.tie_break || []).join(",")) +
          select("input_credit", "Claim GST credit", yesNo, row?.input_credit ?? true) +
          input("split_min_saving_pct", "Split only if it saves at least (%)", row?.split_min_saving_pct ?? "2", { kind: "pct", required: true }) +
          input("max_suppliers", "Most suppliers in an award", row?.max_suppliers ?? 3, { kind: "count", required: true })) +
          '<div class="help" role="status" data-weight-total></div>';
      },
      bind(form) {
        const status = form.querySelector("[data-weight-total]");
        const update = () => {
          const total = weightTotal(weightFields.map((name) => form.elements[name].value || "0"));
          status.textContent = total ? `Weights add up to ${total} of 100.` : "Enter a number in each weight to see the total.";
        };
        form.addEventListener("input", (event) => {
          if (weightFields.includes(event.target.name)) update();
        });
        update();
      },
      validate(values) {
        const total = weightTotal(weightFields.map((name) => values[name]));
        return total === "100" ? "" : `The weights must add up to 100. They add up to ${total}.`;
      },
      payload: (v) => ({ method: v.method, weights: Object.fromEntries(Object.keys(weights).map((key) => [key, v[`weight_${key}`]])),
        tie_break: v.tie_break.split(",").filter(Boolean), input_credit: v.input_credit === "true",
        split_min_saving_pct: v.split_min_saving_pct, max_suppliers: Number(v.max_suppliers) }) },
    { key: "touchless", title: "Touchless orders",
      describe: (row, data) => [
        ["Order limit", row.value_limit == null ? `Buyer approval band · ${F.money(data.buyer_tier_max)}` : F.money(row.value_limit)],
        ["Price tolerance", show("pct", row.price_pct)],
      ],
      fields: (data, row) => grid(input("value_limit", "Order limit (₹)", row?.value_limit, { kind: "inr", placeholder: "Use buyer approval band" }) +
        input("price_pct", "Price tolerance (%)", row?.price_pct, { kind: "pct", required: true })),
      payload: (v) => ({ value_limit: nullable(v.value_limit), price_pct: v.price_pct }) },
    { key: "price-thresholds", title: "Price thresholds", scope: "category", method: "PUT", describe: thresholds,
      fields: thresholdFields, payload: (v, data, scope) => ({ category: nullable(scope.category), values: thresholdValues(data, v) }) },
    { key: "single-source", title: "Single-source items" },
    { key: "non-po-rules", title: "Bills without a PO", scope: "category", company: false,
      describe: (row) => [["Bills without a PO", row.enabled ? "Allowed" : "Blocked"], ["Bill limit", F.money(row.max_value)],
        ["Supporting document", row.supporting_doc || "None"]],
      fields: (data, row) => grid(select("enabled", "Allow bills", yesNo, row?.enabled ?? true) +
        input("max_value", "Bill limit (₹)", row?.max_value, { kind: "inr", required: true }) +
        input("supporting_doc", "Supporting document", row?.supporting_doc)),
      payload: (v, data, scope) => ({ category_code: scope.category, enabled: v.enabled === "true",
        max_value: v.max_value, supporting_doc: nullable(v.supporting_doc.trim()) }) },
    { key: "forward-buy", title: "Forward buys", scope: "forward", describe: thresholds,
      fields: (data, row) => thresholdFields(data, row, true),
      payload: (v, data, scope) => ({ category_code: nullable(scope.category), item_code: nullable(scope.item),
        location_code: nullable(scope.location), ...Object.fromEntries(data.fields.map(({ key, kind }) => [key,
          v[key] === "" ? null : kind === "bool" ? v[key] === "true" : v[key]])) }) },
  ];

  const scopeOf = (row) => row.scope || { category: row.category, item: null, location: null };
  const emptyScope = { category: "", item: "", location: "" };
  const matches = (row, scope) => Object.entries(scope).every(([key, value]) => (scopeOf(row)[key] || "") === value);
  const company = (scope) => !scope.category && !scope.item && !scope.location;
  const filterOptions = (items, initial) => [initial, ...F.options(items)];

  function scopeFilters(spec, data, state) {
    const filter = (name, label, rows, initial) => UI.filterSelect({ name, label,
      options: filterOptions(rows, initial), value: state[name] });
    if (!spec.scope) return "";
    const categories = filter("category", "Category", data.categories, ["", spec.company === false ? "Choose a category" : "Company-wide"]);
    const extra = spec.scope === "forward" ? filter("item", "Item", data.items, ["", "All items"]) +
      filter("location", "Location", data.locations, ["", "All locations"]) : "";
    return `<form class="btn-row" data-buying-filter>${categories}${extra}</form>`;
  }

  function versionHistory(spec, data, versions) {
    return F.history(table("Rule versions", [["version", "Version"], ["start", "From"], ["end", "Through"],
      ["by", "Changed by"], ["at", "Changed on"], ["why", "Reason"], ["value", "Rule"], ["actions", ""]],
    versions.map((row) => ({
      version: `${row.version} · ${versionTitle(row)}`, start: esc(ConfigUI.effectiveDate(row.effective_from, "")),
      end: esc(row.never_used ? "—" : row.effective_to ? UI.date(row.effective_to) : "Open"),
      by: esc(/^user:\d+$/.test(row.by || "") ? "Administrator" : row.by || "—"),
      at: esc(UI.dateTime(row.at)), why: esc(row.note || "—"),
      value: spec.describe(row, data).map(([term, value]) => `<div>${esc(term)} · ${esc(value)}</div>`).join(""),
      actions: versionTitle(row) === "Scheduled" && row === versions[0] ? button("version", "Change", row.version) : "",
    })), "No versions"));
  }

  function changeVersion(host, spec, data, state, opener, refresh) {
    const versions = data.versions.filter((row) => matches(row, state)).sort((a, b) => b.version - a.version);
    const selected = opener.dataset.key ? versions.find((row) => String(row.version) === opener.dataset.key) :
      versions.find((row) => row.in_force) || versions[0];
    F.open(host, opener, {
      title: versions.length ? `Change ${spec.title.toLowerCase()}` : `Set ${spec.title.toLowerCase()}`,
      version: true, minDate: versions[0]?.effective_from, fields: spec.fields(data, selected, !company(state)), refresh,
      bind: spec.bind, check: spec.validate,
      save: (values) => F.write(`${base}${spec.key}`, spec.method || "POST", {
        ...spec.payload(values, data, state), effective_from: values.effective_from, reason: values.reason,
      }),
    });
  }

  function currentSettings(descriptions, title = "Rule in force") {
    return table(title, [["setting", "Setting"], ["value", "In force"]],
      descriptions.map(([setting, value]) => ({ setting: esc(setting), value: esc(value) })));
  }

  function routeOrder(current, usage, category) {
    const values = current?.values || {};
    const routes = [
      ["contract", "Contract", "An active contract covers the item and quantity."],
      ["single_source", "Single source", "The item has a designated supplier."],
      ["emergency", "Emergency", "An approver must agree to the emergency direct buy."],
      ["reorder", "Safe reorder", values.reorder_below == null ? "Use the last supplier if the reorder checks pass."
        : `Use the last supplier below ${F.money(values.reorder_below)} if the reorder checks pass.`],
      ["rfq", "Quotation", values.two_quotes_from == null ? "Ask for quotes when none of the earlier routes applies."
        : `Two quotes from ${F.money(values.two_quotes_from)} · three above ${F.money(values.three_quotes_above)}.`],
    ];
    const visible = usage?.filter((row) => !category || row.category === category) || [];
    const total = visible.reduce((sum, row) => sum + row.items, 0);
    return table("Buying routes in priority order", [["route", "Route"], ["criteria", "When it applies"], ["usage", "Last 90 days"]],
      routes.map(([key, title, criteria], index) => {
        const used = visible.filter((entry) => entry.route === key).reduce((sum, row) => sum + row.items, 0);
        return { route: esc(`${index + 1}. ${title}`), criteria: esc(criteria),
          usage: total ? esc(`${plural(used, "decision")} · ${Math.round(used * 100 / total)}%`) : "No data yet" };
      }));
  }

  function routeCompanionCards({ selection, touchless }) {
    const orderRule = touchless?.versions.find((row) => row.in_force);
    const selectionRule = selection?.versions.find((row) => row.in_force);
    return `<div class="form-grid u-mt-3">${UI.card({ title: "Supplier selection",
      sub: selectionRule ? esc(selection.methods[selectionRule.method] || F.words(selectionRule.method)) : "",
      body: selectionRule ? Charts.hbar({ title: "Supplier selection weights", max: 100,
        points: Object.entries(weights).map(([key, label]) => ({ label, value: selectionRule.weights[key] })),
        format: (value) => `${formatQty(value)}%`,
      }) : UI.recordEmpty("No data yet"),
    })}${UI.card({ title: "Touchless orders", body: orderRule ? UI.facts(rules[2].describe(orderRule, touchless)
      .map(([label, value]) => [label, esc(value)])) : UI.recordEmpty("No data yet") })}</div>`;
  }

  function versionPanel(panel, host, spec, data, state, refresh) {
    const card = UI.card({ title: spec.title, body: `${scopeFilters(spec, data, state)}<div data-buying-version></div>` });
    panel.innerHTML = spec.key === "buying-route"
      ? `<div class="control-columns"><div>${card}${routeCompanionCards(data)}</div><aside data-route-preview></aside></div>` : card;
    const results = panel.querySelector("[data-buying-version]");
    const filter = panel.querySelector("[data-buying-filter]");
    const render = () => {
      if (spec.company === false && !state.category) {
        results.innerHTML = table("Bill rules by category", [["category", "Category"], ["allowed", "Bills without a PO"], ["value", "Bill limit", true], ["doc", "Supporting document"]],
          data.categories.map((category) => {
            const row = data.versions.find((item) => item.category === category.code && item.in_force);
            return { category: esc(category.name || "Name unavailable"), allowed: row?.enabled ? "Allowed" : "Blocked",
              value: esc(F.money(row?.max_value)), doc: esc(row?.supporting_doc || "—") };
          }), "No eligible categories");
        return;
      }
      const versions = data.versions.filter((row) => matches(row, state)).sort((a, b) => b.version - a.version);
      const current = versions.find((row) => row.in_force);
      const descriptions = current ? spec.describe(current, data) : [];
      const wider = spec.company === false || company(state) ? null : data.versions.find((row) => row.in_force && matches(row, emptyScope));
      const status = current ? `${ConfigUI.effectiveDate(current.effective_from, "In force from ")} · Version ${current.version}` :
        spec.company === false ? "Bills without a PO blocked" : company(state) ? "No rule in force" : "Uses the wider rule";
      results.innerHTML = `<div class="suite-form-section"><div class="btn-row"><strong>${esc(status)}</strong>${
        button("version", versions.length ? "New version" : "Set rule", "", true)}</div>${
        spec.key === "buying-route" ? routeOrder(current || wider, data.usage, state.category) : ""}${
        descriptions.length ? currentSettings(descriptions) : ""}${wider ? `<details class="suite-form-section"${current ? "" : " open"}>
          <summary>Company-wide rule</summary>${currentSettings(spec.describe(wider, data), "Company-wide rule")}</details>` : ""}</div>${versionHistory(spec, data, versions)}`;
    };
    if (filter) {
      const fixScope = (changed) => {
        if (spec.scope !== "forward") return;
        const { category, item, location } = filter.elements;
        if (changed === category && category.value) item.value = "";
        if (item.value) category.value = "";
        if (!item.value) location.value = "";
        location.disabled = !item.value;
      };
      fixScope();
      filter.addEventListener("change", (event) => fixScope(event.target));
      UI.bindFilters(filter, { panel: results, onChange: (values) => {
        Object.assign(state, emptyScope, values);
        render();
      } });
    }
    render();
    panel.onclick = (event) => {
      const opener = event.target.closest('[data-config-action="version"]');
      if (opener) changeVersion(host, spec, data, state, opener, refresh);
    };
    if (spec.key === "buying-route") routePreview(panel.querySelector("[data-route-preview]"), data);
  }

  function routePreview(panel, data) {
    const yes = (name, label) => select(name, label, [["false", "No"], ["true", "Yes"]], "false");
    panel.innerHTML = UI.card({ title: "Which route would this take?", body: `<form novalidate aria-label="Buying route example">${grid(
      input("value", "Combined spend (₹)", "", { kind: "inr", required: true, help: "This line plus recent spend on the same item." }) +
      select("category", "Category", [["", "Company-wide"], ...F.options(data.categories)]) + yes("contract", "Contract covers line") +
      yes("single_source", "Single-source item") + yes("emergency", "Emergency"))}<details class="suite-form-section"><summary>Reorder facts</summary>${grid(
      input("days_since_last", "Days since purchase", "", { kind: "days" }) + input("on_time", "On-time deliveries (%)", "", { kind: "pct" }) +
      input("price_change", "Price change (%)", "", { kind: "pct" }))}</details></form>
      <div class="suite-form-section" data-preview role="status" aria-live="polite"></div>` });
    const routes = { contract: "Buy on contract", single_source: "Buy from the designated supplier", emergency: "Emergency direct buy",
      reorder: "Reorder from the previous supplier", rfq: "Request quotations" };
    F.preview(panel.querySelector("form"), panel.querySelector("[data-preview]"), `${base}buying-route/preview`, (result) =>
      `<strong>${esc(routes[result.route] || "Route unavailable")}</strong>${result.min_quotes ? ` · ${esc(plural(result.min_quotes, "quote"))}` : ""}${
        result.needs_agreement ? " · Approval required" : ""}`);
  }

  function singleSource(panel, host, data, state, refresh) {
    const path = `${base}single-source`;
    const itemName = (row) => row.item_name || F.label(data.items, row.item_code, "Former item");
    panel.innerHTML = UI.card({ title: "Single-source items", actions: button("add", "Add item", "", true), body:
      `${input("search", "Search items", state.search, { type: "search" })}<div data-single-source-rows></div>${
        data.history === null ? F.historyUnavailable() : F.changes(data.history, (row) =>
          `${F.label(data.items, row.key, "Former item")} · ${row.new_value ? F.label(data.suppliers, row.new_value, "Former supplier") : "Single source removed"}`)}` });
    const list = panel.querySelector("[data-single-source-rows]");
    function draw(query) {
      state.search = query;
      list.innerHTML = table("Single-source items", [["item", "Item"], ["supplier", "Supplier"], ["reason", "Reason"],
        ["who", "Changed by"], ["date", "Changed on"], ["actions", ""]], data.marks.filter((row) =>
        `${itemName(row)} ${row.supplier_name || ""}`.toLowerCase().includes(query.toLowerCase())).map((row) => ({
        item: esc(itemName(row)), supplier: esc(row.supplier_name || "Former supplier"), reason: esc(row.reason || "—"),
        who: esc(/^user:\d+$/.test(row.marked_by) ? "Administrator" : row.marked_by || "—"), date: esc(UI.dateTime(row.marked_at)),
        actions: `<div class="btn-row">${button("change", "Change", row.item_code, false, `Change supplier for ${itemName(row)}`)}${
          button("remove", "Remove", row.item_code, false, `Remove single source for ${itemName(row)}`)}</div>`,
      })), query ? "No matching items" : "No single-source items");
    }
    draw(state.search || "");
    UI.bindSearch(panel.querySelector('[type="search"]'), draw);
    panel.onclick = (event) => {
      const opener = event.target.closest("[data-config-action]");
      if (!opener) return;
      const row = data.marks.find((mark) => mark.item_code === opener.dataset.key);
      const remove = opener.dataset.configAction === "remove";
      F.open(host, opener, {
        title: remove ? "Remove single source" : row ? "Change single source" : "Add single-source item", refresh,
        fields: `${row ? `<p>${esc(itemName(row))}</p>` : select("item_code", "Item", [["", "Choose an item"], ...F.options(data.items.filter((item) =>
          !data.marks.some((mark) => mark.item_code === item.code)))], "", { required: true })}${
          remove ? `<p class="cell-muted">This item returns to the standard buying route.</p>` : select("supplier_code", "Supplier",
            [["", "Choose a supplier"], ...F.options(data.suppliers)], row?.supplier_code, { required: true })}`,
        submit: remove ? "Remove source" : "Save change",
        save: ({ item_code, supplier_code, reason }) => F.write(`${path}/${encodeURIComponent(row?.item_code || item_code)}`,
          remove ? "DELETE" : "PUT", { supplier_code, reason }),
      });
    };
  }

  async function render(container) {
    if (!Auth.can("admin.rules")) { container.innerHTML = UI.noAccess({ what: "buying rules" }); return; }
    container.innerHTML = ConfigUI.header("Buying rules") + `<div data-config-buying>${UI.tabs("config-buying-tabs",
      rules.map(({ key, title }) => ({ key, label: title,
        html: `<div data-buying-panel="${key}">${UI.skeletonRows(4, `Loading ${title.toLowerCase()}`)}</div>` })), rules[0].key)}</div>`;
    const host = container.querySelector("[data-config-buying]");
    const loads = new Map();
    for (const spec of rules) {
      const panel = host.querySelector(`[data-buying-panel="${spec.key}"]`);
      const state = { ...emptyScope };
      async function refresh() {
        try {
          const overview = (path) => spec.key === "buying-route" ? API.getJSON(base + path).catch(() => null) : null;
          const [data, history, usage, selection, touchless] = await Promise.all([API.getJSON(`${base}${spec.key}`),
            spec.key === "single-source" ? F.readChanges("item_single_source") : null,
            overview("buying-route-usage"), overview("supplier-selection"), overview("touchless")]);
          if (!panel.isConnected) return;
          if (spec.key === "single-source") singleSource(panel, host, { ...data, history }, state, refresh);
          else versionPanel(panel, host, spec, { ...data, usage, selection, touchless }, state, refresh);
        } catch (error) {
          if (panel.isConnected) panel.innerHTML = error.status === 403 ? UI.noAccess({ error, what: spec.title.toLowerCase() }) :
            UI.errorState({ title: `${spec.title} unavailable`, text: error.detail || "Reload to try again." });
        }
      }
      loads.set(spec.key, refresh);
    }
    function loadSelected() {
      const key = host.querySelector('[role="tab"][aria-selected="true"]')?.dataset.tab;
      const load = loads.get(key);
      if (load) { loads.delete(key); return load(); }
    }
    const tabs = host.querySelector('[role="tablist"]');
    const observer = new MutationObserver(() => { void loadSelected(); });
    observer.observe(tabs, { subtree: true, attributes: true, attributeFilter: ["aria-selected"] });
    await loadSelected();
  }

  return { render };
})();

Router.register("configuration-buying", ConfigurationBuyingView);
