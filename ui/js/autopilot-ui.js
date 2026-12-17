/** Mount a dashboard beside its work queue and a record timeline inside its Activity outlet. */
const AutopilotUI = (() => {
  const esc = escapeHtml;
  const actions = {
    "request.create": "Requisition created", "request.approve": "Requisition approved by policy",
    "stock_check.confirm": "Stock check",
    "source.route": "Buying route", "rfq.send": "RFQ sent", "rfq.award": "Award selected",
    "po.draft": "PO drafted", "po.issue": "PO issued", "po.send": "PO sent",
  };
  const checks = {
    stale_data: "ERP freshness", duplicate: "Duplicate demand", no_budget: "Budget",
    supplier_ineligible: "Supplier eligibility", contract_no_room: "Contract headroom",
    price_jump: "Price check", too_few_quotes: "Qualifying quotes", daily_cap: "Daily cap",
    unclear_rule: "Rule resolution", over_limit_request: "Requisition limit", over_limit_po: "PO limit",
  };
  const fields = {
    taxable: "Value before GST", po_taxable: "PO value before GST", limit: "Limit before GST",
    daily_cap_value: "Daily value cap", daily_cap_count: "Daily PO cap", count: "POs counted",
    next_count: "PO count including this order", next_taxable: "Value including this order", limit_pct: "Price limit (%)",
    baseline: "Baseline price", unit_price: "Unit price", counted_taxable: "Value counted",
    available: "Available budget", supplier_reason: "Supplier status", lines: "Lines",
    baseline_unit_price: "Reference unit price", proposed_unit_price: "Proposed unit price",
    last_synced_at: "Last synced", threshold_hours: "Maximum age (hours)", available_at: "Release time",
    remaining_value: "Contract value remaining", draw_value: "Value required",
  };
  const moneyFields = new Set([
    "taxable", "po_taxable", "limit", "daily_cap_value", "next_taxable", "available", "baseline",
    "unit_price", "price", "value", "total", "amount", "net", "counted_taxable", "baseline_unit_price",
    "proposed_unit_price", "remaining_value", "draw_value",
  ]);
  const paths = { request: "requisitions", rfq: "rfqs", po: "purchase-orders", material_request: "material-requests" };
  const eventNames = {
    "request.approved": "Requisition approved", "rfq.send": "RFQ invitations queued", "rfq.award": "Award made",
    "tds.propose": "Proposed tax deduction at source",
    "po.send": "Purchase order sent", "grn.post": "Receipt posted", "grn.inspect": "Receipt inspected", "grn.reverse": "Receipt reversed",
    "autopilot.decision": "Autopilot decision", "autopilot.po_prepare": "PO prepared for dispatch",
    "demand.import": "ERP file loaded", "material_request.create": "Material request created",
    "stock_check.propose": "Stock check prepared", "stock_check.confirm": "Stock check confirmed",
  };
  const dashboardRoles = new Set(["buyer", "purchase_manager", "director", "admin"]);
  const words = (value) => String(value ?? "").replace(/[._]/g, " ").replace(/^./, (first) => first.toUpperCase());
  const integer = new Intl.NumberFormat("en-IN");
  function inr(value) {
    const parts = /^(-?)(\d+)\.(\d{3,})$/.exec(String(value));
    return parts ? `${parts[1] ? "−" : ""}₹${integer.format(BigInt(parts[2]))}.${parts[3]}` :
      DashKit.inr(DashKit.paise(value));
  }
  const badge = '<span class="ap-badge">Autopilot</span>';

  function recordLink({ kind, ref }) {
    return Object.hasOwn(paths, kind)
      ? `<a class="doc-no" href="#/${paths[kind]}/${encodeURIComponent(ref)}">${esc(ref)}</a>`
      : `<span class="doc-no">${esc(ref)}</span>`;
  }

  function dashboardList(title, group, render) {
    return `<section class="ap-lane"><h3>${title} <span class="ap-count">${integer.format(group.count)}</span></h3>
      ${group.items.length ? `<ul>${group.items.map(render).join("")}</ul>` : '<p class="ap-muted">None</p>'}</section>`;
  }

  function done(row) {
    const at = row.at ? DashKit.dateTime(row.at).split(", ").at(-1) : "";
    return `<li><div class="ap-line">${recordLink(row.subject)}${row.value != null ? `<strong>${esc(UI.wholeMoney(row.value))}</strong>` : ""}
      ${at ? `<time class="ap-muted" datetime="${esc(row.at)}">${esc(at)}</time>` : ""}</div>
      <span class="ap-muted">${esc(actions[row.action] || words(row.action))}${row.action === "rfq.send" && row.value != null ? " · Estimate" : ""}</span></li>`;
  }

  function stop(row) {
    const reason = DashKit.text(row.reason || checks[row.failed_check] || words(row.action), { wholeMoney: true });
    return `<li>${recordLink(row.subject)}<span class="ap-stop-reason" title="${esc(reason)}">${esc(reason)}</span>
      <span class="ap-muted">${esc(row.owner || "Unassigned")}</span></li>`;
  }

  function outgoing(row, index) {
    return `<li>${recordLink(row.subject)}<strong>${esc(UI.wholeMoney(row.value))}</strong>
      <time data-ap-countdown="${index}" datetime="${esc(row.expires_at)}" title="${esc(DashKit.dateTime(row.expires_at))}"></time>
      ${row.can_undo ? `<button type="button" class="btn btn-sm" data-ap-undo-toggle aria-expanded="false">Undo</button>
      <form class="ap-undo-form" data-ap-undo="${index}" hidden>
        <label class="field">Reason<input name="reason" required></label>
        <button class="btn btn-sm" type="submit">Undo order</button>
        <button class="btn btn-sm" type="button" data-ap-undo-cancel>Cancel</button>
        <span role="status" class="ap-muted"></span>
      </form>` : ""}</li>`;
  }

  function wireUndo(panel, data, api, reload) {
    const serverNow = Date.parse(data.now);
    const loadedAt = performance.now();
    const clocks = [...panel.querySelectorAll("[data-ap-countdown]")];
    const remaining = (row) => Math.max(0, Math.ceil((Date.parse(row.expires_at) - serverNow - (performance.now() - loadedAt)) / 1000));
    function tick() {
      if (!panel.isConnected || !clocks.some((clock) => panel.contains(clock))) return;
      let pending = false;
      for (const clock of clocks) {
        const seconds = remaining(data.outgoing.items[clock.dataset.apCountdown]);
        const hours = Math.floor(seconds / 3600);
        clock.textContent = seconds ? `${hours ? hours + "h " : ""}${Math.floor(seconds % 3600 / 60)}m ${String(seconds % 60).padStart(2, "0")}s` : "Window closed";
        const toggle = clock.parentElement.querySelector("[data-ap-undo-toggle]");
        if (!seconds && toggle) {
          toggle.disabled = true;
          clock.parentElement.querySelector("button[type=submit]").disabled = true;
        }
        pending ||= seconds > 0;
      }
      if (pending) setTimeout(tick, 1000);
    }
    panel.querySelectorAll("[data-ap-undo]").forEach((form) => {
      const row = data.outgoing.items[form.dataset.apUndo];
      const toggle = form.previousElementSibling;
      const button = form.querySelector("button");
      const status = form.querySelector("[role=status]");
      toggle.onclick = () => {
        form.hidden = !form.hidden;
        toggle.setAttribute("aria-expanded", String(!form.hidden));
        if (!form.hidden) form.elements.reason.focus();
      };
      form.querySelector("[data-ap-undo-cancel]").onclick = () => {
        form.hidden = true;
        toggle.setAttribute("aria-expanded", "false");
        if (!toggle.disabled) toggle.focus();
      };
      form.onsubmit = async (event) => {
        event.preventDefault();
        const reason = form.elements.reason.value.trim();
        if (!reason) { status.textContent = "Enter a reason"; return; }
        if (!remaining(row)) return;
        button.disabled = true;
        status.textContent = "";
        let result;
        try {
          result = await api.postJSON(`/api/purchase-orders/${encodeURIComponent(row.subject.ref)}/undo`,
            { version: row.subject.version, reason });
          if (!result.ok) throw new Error(typeof result.data?.detail === "string" ? result.data.detail : "Undo unavailable");
        } catch (error) {
          status.textContent = error.message || "Undo unavailable";
          button.disabled = !remaining(row);
          return;
        }
        const href = `#/purchase-orders/${encodeURIComponent(row.subject.ref)}`;
        UI.actionToast({ number: row.subject.ref, outcome: "withdrawn", next: result.data?.next, href });
        if (panel.isConnected) await reload(`${row.subject.ref} withdrawn`);
      };
    });
    if (clocks.length) tick();
  }

  /** Attach to a role dashboard. Pass its role, active plant and optional API client. */
  function mountDashboard(host, { role, plant, api = API, onSummary } = {}) {
    if (!host.isConnected || !dashboardRoles.has(role) || host.querySelector(".ap-dashboard")) return;
    if (host.querySelector("[data-money-work-controls]") && Router.context?.params?.money_work) return;
    const after = host.querySelector('[data-buy-cell="work"], [data-money-card="work"]');
    if (!after) return;
    const panel = document.createElement("div");
    panel.className = "dash-slot ap-dashboard";
    const slot = host.querySelector("[data-buyer-autopilot], [data-approver-side]");
    if (slot) slot.appendChild(panel);
    else after.after(panel);
    const path = "/api/autopilot/dashboard" + (plant ? "?" + new URLSearchParams({ plant }) : "");
    const report = "#/automated-report" + (plant ? "?" + new URLSearchParams({ plant }) : "");
    const link = `<div class="dash-list-foot"><a class="dash-text-link" href="${esc(report)}" aria-label="View all Autopilot activity">Open report</a></div>`;
    const paint = (body, context) => { panel.innerHTML = DashKit.section({
      title: role === "director" ? "Automation health" : "Automated actions today", body: body + link, context,
    }); };
    async function load(message = "") {
      paint('<p class="dash-empty" role="status">Loading…</p>');
      try {
        const data = await UI.readWithin(api.getJSON(path));
        if (!panel.isConnected) return;
        const count = data.trial_po_count;
        const mode = data.mode === "off" ? "Autopilot is off"
          : data.mode === "trial" ? (count == null ? "Autopilot is in trial" : `Trial: would have issued ${plural(count, "PO")} today`) : "";
        onSummary?.(data, report);
        const summary = role === "director" ? UI.statStrip([
          { label: "Done today", value: data.done.count }, { label: "Going out soon", value: data.outgoing.count },
          { label: "Held for a person", value: data.stopped.count },
        ], "Autopilot status") : "";
        paint(`${message ? `<p class="dash-empty" role="status">${UI.documentText(message)}</p>` : ""}${summary}
          <div class="ap-dashboard-lists">
            ${dashboardList("Done today", data.done, done)}
            ${dashboardList("Going out soon", data.outgoing, outgoing)}
            ${dashboardList("Stopped", data.stopped, stop)}
          </div>`, mode);
        wireUndo(panel, data, api, load);
      } catch (error) {
        if (!panel.isConnected) return;
        if (error?.status === 403) panel.remove();
        else {
          paint(`<p class="dash-empty" role="status">${message ? UI.documentText(message) + " · " : ""}Autopilot could not load
            <button type="button" class="btn btn-sm" data-ap-retry>Retry</button></p>`);
          panel.querySelector("[data-ap-retry]").onclick = () => load(message);
        }
      }
    }
    void load();
  }

  function valueText(value, key) {
    if (value == null) return "—";
    if (typeof value === "boolean") return value ? "Yes" : "No";
    if (moneyFields.has(key)) return inr(value);
    if (key === "last_synced_at" || key === "available_at") return DashKit.dateTime(value);
    return DashKit.text(value);
  }

  function evidence(value, key) {
    if (Array.isArray(value)) return value.length ? `<ul>${value.map((item) => `<li>${evidence(item, key)}</li>`).join("")}</ul>` : "None";
    if (value && typeof value === "object") {
      const entries = Object.entries(value);
      return entries.length ? `<dl class="ap-facts">${entries.map(([name, item]) =>
        `<div><dt>${esc(fields[name] || words(name))}</dt><dd>${evidence(item, name)}</dd></div>`).join("")}</dl>` : "None";
    }
    return esc(valueText(value, key));
  }

  function why(decision) {
    const title = decision.action === "rfq.award" ? "Award" : actions[decision.action] || words(decision.action);
    const result = { allow: "Allowed", stop: "Stopped", trial: "Trial", external: "ERP owned", disabled: "Off" }[decision.decision];
    const failed = decision.checks.filter((check) => check.status === "fail").map((check) => checks[check.code] || words(check.code));
    return `<section class="ap-decision">
      <h3>${esc(title)} · ${esc(result)}</h3>
      <p class="ap-muted">${esc(DashKit.dateTime(decision.at))}${decision.policy_revision == null ? "" : ` · Policy v${esc(decision.policy_revision)}`}${decision.version == null ? "" : ` · Record version ${esc(decision.version)}`}</p>
      ${decision.decision === "trial" && decision.trial_outcome ? `<p>${decision.trial_outcome === "allow" ? "Would proceed" : "Would stop"}</p>` : ""}
      ${decision.decision === "stop" && decision.reason ? `<p>${esc(DashKit.text(decision.reason))}</p>` : ""}
      ${decision.decision === "stop" ? `<p>${failed.length ? `Failed · ${esc(failed.join(", "))} · ` : ""}Owner · ${esc(decision.owner || "Unassigned")}</p>` : ""}
      <ul class="ap-checks">${decision.checks.map((check) => `<li>
        <strong>${esc(checks[check.code] || words(check.code))}</strong>
        <span class="ap-result" data-result="${esc(check.status)}">${esc({ pass: "Pass", fail: "Fail", skip: "Skipped" }[check.status] || words(check.status))}</span>
        ${Object.keys(check.evidence || {}).length ? evidence(check.evidence) : ""}
      </li>`).join("")}</ul>
    </section>`;
  }

  function activityItem(row) {
    return `<li><strong>${row.no ? `${UI.documentNumber(row.no)} · ` : ""}${esc(eventNames[row.action] || words(row.action))}</strong> <span class="ap-muted">${esc(row.actor)} ·
      <time datetime="${esc(row.at)}">${esc(DashKit.dateTime(row.at))}</time></span>
      ${row.reason ? `<div>${esc(DashKit.text(row.reason))}</div>` : ""}
      ${row.changes.length ? `<ul class="ap-changes">${row.changes.map(({ field, before, after }) =>
        `<li><strong>${esc(fields[field] || words(field))}</strong> ${before == null ? "" : `${evidence(before, field)} → `}${evidence(after, field)}</li>`).join("")}</ul>` : ""}
    </li>`;
  }

  function whyPanel(summary, decisions) {
    return `<details class="ap-record ap-why"><summary>${summary}</summary>${decisions.map(why).join("")}</details>`;
  }

  /** Mount the record's Autopilot activity, with heading evidence where the page has no insight section. */
  function mountRecord(container, kind, ref, { headingEvidence = true } = {}) {
    const outlet = container.querySelector("[data-autopilot-activity]");
    const timeline = document.createElement("section");
    timeline.className = "ap-record ap-activity";
    timeline.setAttribute("aria-label", headingEvidence ? "Activity" : "Autopilot activity");
    (outlet || container).append(timeline);
    timeline.innerHTML = `${headingEvidence ? "<h2>Activity</h2>" : "<h3>Autopilot activity</h3>"}<ol></ol><p class="ap-muted" role="status"></p><button type="button" class="btn btn-sm" hidden>Load more</button>`;
    const list = timeline.querySelector("ol");
    const status = timeline.querySelector("[role=status]");
    const more = timeline.querySelector("button");
    const path = `/api/records/${kind}/${encodeURIComponent(ref)}/activity`;
    const header = container.querySelector(".page-header");
    let cursor = 0;
    async function load() {
      more.disabled = true;
      status.textContent = "Loading…";
      try {
        const page = await API.getJSON(path + (cursor ? "?after_id=" + cursor : ""));
        if (!timeline.isConnected) return;
        if (headingEvidence && !cursor && page.decisions?.length && header?.isConnected) {
          header.querySelector("h1")?.insertAdjacentHTML("beforeend", " " + badge);
          header.insertAdjacentHTML("afterend", whyPanel("Why Autopilot?", page.decisions));
          const award = container.querySelector("[data-autopilot-award]");
          const awards = page.decisions.filter((decision) => decision.action === "rfq.award");
          if (award && awards.length) {
            award.innerHTML = whyPanel("Award · " + badge + " · Why", awards);
          }
        }
        list.insertAdjacentHTML("beforeend", page.items.map(activityItem).join(""));
        cursor = page.next_after_id;
        more.textContent = "Load more";
        more.hidden = !cursor;
        status.textContent = list.children.length ? "" : "No activity";
      } catch (error) {
        status.textContent = error.status === 403 ? "Activity unavailable for this role" : "Activity unavailable";
        more.textContent = "Retry";
        more.hidden = error.status === 403;
      } finally {
        more.disabled = false;
      }
    }
    more.onclick = load;
    void load();
  }

  /** Render the existing report's decision log for administrators with journal-only access. */
  function logReport(entries) {
    return DashKit.section({ title: "Autopilot decisions", body: entries.length ? entries.map((row) =>
      `<details class="ap-record ap-why"><summary>${esc(row.subject_ref)} · ${esc(actions[row.action] || words(row.action))}
        · ${esc(DashKit.dateTime(row.occurred_at))}</summary>${why({
        ...row, at: row.occurred_at, version: row.subject_version, reason: row.reason_text,
        trial_outcome: row.evidence?.would_outcome, owner: row.assignee_name,
      })}</details>`).join("") : '<p class="ap-muted">No decisions</p>' });
  }

  function flowActivity(entries) {
    return `<section class="ap-record ap-activity"><h2>Activity</h2><ol>${entries.map((row) => {
      if (!row.decision) return activityItem(row);
      const decision = row.decision;
      const result = decision.decision === "stop" ? "Held" : decision.decision === "allow" ? "Passed" : words(decision.decision);
      const action = actions[decision.action] || words(decision.action);
      const label = [row.no, row.item, action, result, row.actor, DashKit.dateTime(row.at)].filter(Boolean).map((value) => UI.documentText(value)).join(" · ");
      return `<li><details><summary>${label}</summary>${why(decision)}</details></li>`;
    }).join("")}</ol></section>`;
  }

  return { mountDashboard, mountRecord, logReport, flowActivity };
})();
