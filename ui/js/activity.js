/** Mount the role's activity in a record page or preview outlet. */
UI.activity = async (container, { type, id, view, milestones = "", fallback = [], decisionTrail = true, priceProposal } = {}) => {
  if (!container || !type || id == null || id === "") return;
  const host = document.createElement("section");
  const trail = document.createElement("div");
  trail.dataset.recordDecisionTrail = "";
  host.className = "card record-activity";
  host.setAttribute("aria-label", "Activity");
  container.replaceChildren(trail, host);
  const reveal = !container.closest("dialog, .suite-side") &&
    new URLSearchParams(window.location.hash.split("?")[1]).get("trail") === "1";
  if (decisionTrail) void DecisionTrail.mount(trail, { type, id, reveal, priceProposal });
  const esc = escapeHtml;
  const title = '<h2 class="card-title">Activity</h2>';
  const record = ({ id: ref, href }) => {
    if (ref == null) return "";
    return href?.startsWith("#/") ? `<a href="${esc(href)}">${esc(ref)}</a>` : esc(ref);
  };
  const localActivity = fallback.length ? UI.timeline(fallback) : "";
  const head = container.closest(".suite-side")?.querySelector(".suite-side-heading")
    || container.closest("#appContent")?.querySelector(".page-header");
  head?.querySelector("[data-automatic-reason]")?.remove();
  const automatic = (reason) => `<span class="record-automatic">Automatic: ${esc(UI.displayText(reason))}</span>`;
  const readReasons = (kind, ref) =>
    API.getJSON(`/api/workspace/automatic/${encodeURIComponent(kind)}/${encodeURIComponent(ref)}`).catch(() => []);
  const ownReasons = readReasons(type, id);
  void ownReasons.then((reasons) => {
    if (!reasons.length || !container.contains(host) || !head?.isConnected) return;
    const summaries = [...new Set(reasons.map((row) => row.reason))];
    head.insertAdjacentHTML("beforeend", `<div data-automatic-reason>${summaries.map(automatic).join("")}</div>`);
  });
  host.innerHTML = title + milestones + '<p role="status">Loading activity…</p>';
  try {
    view ??= typeof WorkViews !== "undefined" ? WorkViews.active() : "";
    const data = await API.getJSON(`/api/activity/${encodeURIComponent(type)}/${encodeURIComponent(id)}?view=${encodeURIComponent(view || "")}`);
    if (!container.contains(host) || !container.isConnected) return;
    const now = data.current.map((step) => `<li>${record(step)}
      ${step.who ? `<span class="record-activity-owner">${esc(UI.actorName(step.who))}</span>` : ""}
      <strong>${esc(step.action)}</strong></li>`).join("");
    const routes = { requisitions: "request", rfqs: "rfq", "purchase-orders": "po",
      "material-requests": "material_request", "store-check": "stock_check", mrp: "mrp_run",
      receiving: "goods_receipt", invoices: "invoice" };
    const related = new Map();
    for (const step of data.events) {
      const kind = routes[step.href?.split("/")[1]];
      if (step.id !== id && kind && ["Autopilot", "System"].includes(step.who) && !related.has(step.id)) {
        related.set(step.id, readReasons(kind, step.id));
      }
    }
    const reasons = await ownReasons;
    for (const [ref, pending] of related) related.set(ref, await pending);
    if (!container.contains(host) || !container.isConnected) return;
    const matched = new Set();
    const sameMoment = (a, b) => a && b && Date.parse(a) === Date.parse(b);
    const annotated = data.events.map((step) => {
      const result = (step.id === id ? reasons : related.get(step.id) || [])
        .filter((row) => sameMoment(row.at, step.at) && !matched.has(row));
      result.forEach((row) => matched.add(row));
      return { ...step, reasons: [...new Set(result.map((row) => row.reason))] };
    });
    for (const row of reasons.filter((entry) => !matched.has(entry))) {
      annotated.push({ id, at: row.at, who: "System", reasons: [row.reason],
        action: ({
          "po.touchless_check": "Checked the order before automatic dispatch",
          "po.issue.queued": "Queued the order", "po.issue.committed": "Approved the order", "po.issue.sent": "Sent the order",
          "rfq.send.queued": "Queued the quotation request", "rfq.send.sent": "Sent the quotation request",
          "po.promised_date_change": "Updated the supplier’s delivery date",
          "po.commitment": "Recorded the supplier’s commitment",
          "po.supplier_amendment": "Updated the order after a supplier change",
        })[row.action] || "Updated the record" });
    }
    annotated.sort((a, b) => String(a.at || "").localeCompare(String(b.at || "")));
    const events = annotated.map((step) => `<li${step.mine ? ' class="record-activity-mine"' : ""}>
      <strong>${esc(step.action)}</strong>
      <span>${step.mine ? "You" : esc(UI.actorName(step.who) || "Person not recorded")}</span>
      <span>${record(step)}</span>
      ${step.at ? `<time datetime="${esc(step.at)}">${esc(step.at.length === 10 ? UI.date(step.at) : UI.dateTime(step.at))}</time>` : ""}
      ${step.reasons.map(automatic).join("")}
    </li>`).join("");
    host.innerHTML = title + (now ? `<div class="record-activity-current"><h3>Now and next</h3><ul>${now}</ul></div>` : "") + milestones +
      (events ? `<ol class="record-activity-events" aria-label="Activity from first to last">${events}</ol>` :
        localActivity || (milestones ? "" : '<p>No earlier activity available in this work view.</p>'));
  } catch (error) {
    if (!container.contains(host) || !container.isConnected) return;
    host.innerHTML = title + milestones + localActivity + (error.status === 403
      ? '<p>Activity is unavailable in this work view.</p>'
      : error.status === 404 ? '<p>No activity found for this record.</p>'
        : '<p role="status">Activity could not load.</p><button type="button" class="btn btn-sm">Try again</button>');
    host.querySelector("button")?.addEventListener("click", () => { void UI.activity(container, { type, id, view, milestones, fallback, decisionTrail, priceProposal }); });
  }
};
