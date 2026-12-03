/** Stored decision evidence shared by records and work lists. */
const DecisionTrail = (() => {
  const title = "How the system decided";
  const esc = escapeHtml;
  const words = (value) => UI.displayText(String(value || "")).trim();
  const initial = (value) => value.replace(/^[A-Z](?=[a-z])/, (letter) => letter.toLowerCase());
  const phrase = (value) => words(value).replace(/[.!?]+$/, "");

  function line(step) {
    const reason = phrase(step.reason);
    const checked = phrase(step.checked);
    const action = phrase(step.action);
    const rule = words(step.rule);
    const basis = reason || checked || rule;
    const start = step.mine && basis ? "Came to you because " + initial(basis) : checked;
    const result = [start && action ? start + " → " + initial(action) : start || action,
      step.mine && basis !== checked ? checked : "",
      reason && !(step.mine && basis === reason) && reason !== checked ? reason : "",
      rule && !(step.mine && basis === rule) ? "(" + rule + ")" : "",
      step.mine && !basis ? "With you" : step.who && !step.mine ? "With " + step.who : "",
    ].filter(Boolean).join(" · ");
    return esc(result);
  }

  function reasonLine(reason) {
    const text = phrase(reason);
    return text ? `<span class="decision-trail-why" title="${esc(text)}"><span class="sr-only">Why this is here. </span>${esc(text)}</span>` : "";
  }

  function read(type, id) {
    return API.getJSON(`/api/activity/decision-trail/${encodeURIComponent(type)}/${encodeURIComponent(id)}`);
  }

  function recordFromHref(href, id) {
    const path = String(href || "").split("?")[0];
    const routes = {
      requisitions: "request", "material-requests": "material_request", "store-check": "stock_check",
      rfqs: "rfq", "purchase-orders": "po", receiving: "goods_receipt",
      "quality-inspection/pending": "goods_receipt", invoices: "invoice", "payments/runs": "payment_run",
    };
    const match = Object.entries(routes).find(([route]) => path === `#/${route}/${encodeURIComponent(id)}`);
    return match ? { type: match[1], id } : null;
  }

  async function mount(host, { type, id, version, expanded, data, reveal = false, priceProposal } = {}) {
    if (!host || !type || id == null || id === "") return;
    expanded ??= !host.closest("dialog, .suite-side");
    const section = document.createElement("section");
    section.className = "card decision-trail";
    section.setAttribute("aria-label", title);
    section.hidden = true;
    host.replaceChildren(section);
    let result;
    try {
      result = await (data || read(type, id).catch((error) => {
        if (error.status === 403 && priceProposal) return read("proposal", priceProposal);
        throw error;
      }));
    } catch (error) {
      if (!host.contains(section) || !host.isConnected || [403, 404].includes(error.status)) return;
      section.hidden = false;
      section.innerHTML = '<p role="status">Decision steps could not load.</p><button type="button" class="btn btn-sm">Try again</button>';
      section.querySelector("button").onclick = () => void mount(host, { type, id, version, expanded, reveal, priceProposal });
      return;
    }
    if (!host.contains(section) || !host.isConnected) return;
    const steps = version == null ? result.steps : result.steps.filter((step) => step.version === String(version));
    if (!steps.length && !reveal) return;
    const list = (rows) => `<ol class="decision-trail-steps">${rows.map((step) =>
      `<li>${line(step)}${version == null && step.version && type === "po" ? `<span class="decision-trail-version"> · Version ${esc(step.version)}</span>` : ""}</li>`).join("")}</ol>`;
    const collapsed = !expanded && steps.length > 3;
    section.hidden = false;
    const record = version != null ? " · Version " + esc(version) : type === "quote" ? " · " + esc(id) : "";
    section.innerHTML = `<h2 class="card-title">${title}${record}</h2>
      <div data-trail-steps>${steps.length ? list(collapsed ? steps.slice(-3) : steps) : "<p>No decision steps recorded.</p>"}</div>
      ${collapsed ? '<button type="button" class="btn btn-sm" data-trail-toggle aria-expanded="false">Show all steps</button>' : ""}
      ${version == null && result.current?.who ? `<p class="decision-trail-current">${esc("Now with " + result.current.who)} · ${esc(result.current.action)}</p>` : ""}`;
    section.querySelector("[data-trail-toggle]")?.addEventListener("click", (event) => {
      const button = event.currentTarget;
      const show = button.getAttribute("aria-expanded") === "false";
      section.querySelector("[data-trail-steps]").innerHTML = list(show ? steps : steps.slice(-3));
      button.setAttribute("aria-expanded", String(show));
      button.textContent = show ? "Show last 3 steps" : "Show all steps";
    });
    if (reveal) section.scrollIntoView({ block: "center" });
  }

  return { mount, read, reasonLine, recordFromHref };
})();
