const WorkRecommendations = {
  path: "/api/ai/cards/work/refresh",
  permissions: [
    "request.create", "request.view_own", "request.approve", "rfq.create", "po.create",
    "stock.issue", "material.manage", "invoice.view", "invoice.book", "invoice.match",
    "invoice.approve", "payment.propose", "payment.approve", "mrp.run",
  ],

  kinds: {
    requisitions: "request", rfqs: "rfq", contracts: "contract", vendors: "supplier",
    invoices: "invoice", "material-requests": "material_request",
  },

  attachPreview(panel, href) {
    if (!href?.startsWith("#/")) return;
    const { route, id, restricted } = Router.resolve(href);
    const body = panel.querySelector(".suite-side-body");
    if (body && id && !restricted && this.kinds[route]) this.attach(body, this.kinds[route], decodeURIComponent(id));
  },

  attachPage(root, route, id, params) {
    if (["dashboard", "my-work"].includes(route) && !id) {
      this.attach(root);
    } else if (this.kinds[route] && id && id !== "new") {
      this.attach(root, this.kinds[route], decodeURIComponent(id));
    } else if (route === "inventory" && params.advice_item) {
      this.attach(root, "stock_item", params.advice_item);
    } else if (route === "mrp" && !id) {
      this.attach(root, "forecast", params.forecast);
    }
  },

  attach(root, kind, ref) {
    if (!Auth.can(...this.permissions) || root.querySelector("[data-work-recommendations]")) return;
    const host = document.createElement("section");
    host.dataset.workRecommendations = "";
    host.setAttribute("aria-label", "Recommendations");
    const heading = root.querySelector(".object-header, .page-header");
    if (heading) heading.after(host);
    else root.prepend(host);
    void this.load(host, { kind, ref });
  },

  async load(host, subject) {
    try {
      const response = await Auth.fetch(this.path, {
        method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(subject),
      });
      if (!response.ok) throw await API.failure(this.path, response);
      const { items } = await response.json();
      if (!host.isConnected || !items.length) return;
      host.className = "u-stack u-mb-3";
      const extra = !subject.ref;
      host.innerHTML = items.map((card) => {
        const evidence = card.facts.map((fact) => [
          fact.label, UI.documentText(this.factValue(fact)),
        ]);
        const record = extra ? this.recordLabel(card) : "";
        const number = record && !card.advice.includes(record) ? record : "";
        return `<div data-work-card="${card.id}">${UI.aiCard({
          title: card.title,
          label: "Recommendation",
          text: `${number ? UI.documentNumber(number) + " · " : ""}${UI.documentText(UI.displayText(card.advice))}`,
          evidence: `<details><summary>Evidence</summary>${UI.facts(evidence)}</details>`,
          acceptId: `work-act-${card.id}`, acceptLabel: "Act", dismissId: `work-dismiss-${card.id}`,
        })}</div>`;
      }).join("");
      for (const card of items) {
        const wrap = host.querySelector(`[data-work-card="${card.id}"]`);
        wrap.querySelector(`#work-act-${card.id}`).onclick = () => this.decide(host, wrap, card, "accept");
        wrap.querySelector(`#work-dismiss-${card.id}`).onclick = () => this.decide(host, wrap, card, "dismiss");
      }
    } catch (error) {
      if (!host.isConnected || error.status === 403) return;
      host.innerHTML = UI.errorState({ title: "Recommendations could not load", text: "Reload the page to try again." });
    }
  },

  factValue(fact) {
    if (typeof fact.value === "string" && /^\d{4}-\d{2}-\d{2}$/.test(fact.value)) return UI.date(fact.value);
    return fact.value ?? "—";
  },

  recordLabel(card) {
    const { type, ref } = card.subject;
    return ["request", "rfq", "invoice", "material_request", "contract"].includes(type) ? ref : "";
  },

  async decide(host, wrap, card, action) {
    const buttons = wrap.querySelectorAll("button");
    buttons.forEach((button) => { button.disabled = true; });
    wrap.setAttribute("aria-busy", "true");
    const path = `/api/ai/cards/${card.id}/decide`;
    try {
      const response = await Auth.fetch(path, {
        method: "POST",
        headers: { "Content-Type": "application/json", "Idempotency-Key": `work-advice-${card.id}-${card.revision}-${action}` },
        body: JSON.stringify({ revision: card.revision, action }),
      });
      if (!response.ok) throw await API.failure(path, response);
      const decision = await response.json();
      wrap.remove();
      if (!host.querySelector("[data-work-card]")) host.remove();
      if (decision.href) {
        UI.toast("Recommendation opened", "success", decision.href);
        window.location.hash = decision.href;
      } else {
        UI.toast("Recommendation dismissed", "success");
      }
    } catch (error) {
      UI.toast(error.detail || "The recommendation could not be updated. Try again.", "error");
    } finally {
      wrap.removeAttribute("aria-busy");
      buttons.forEach((button) => { button.disabled = false; });
    }
  },
};
