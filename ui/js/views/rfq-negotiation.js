/**
 * The Negotiation tab of an RFQ (owner, 12 Dec; mock comparison-v3/negotiation.html): four boxes, the price map of every
 * item on one scale (landed, a unit, before GST), the rounds, and the Draft negotiation panel. Every figure comes from
 * GET /api/rfqs/{no}/negotiation; this file only lays it out and places the dots. The comparison tab is not touched.
 */
const esc = (value) => escapeHtml(value ?? "");
const money = (value) => UI.money(value, true);
const num = (value) => Number(value);
const sign = (value) => (num(value) < 0 ? "−" : "");
const absMoney = (value) => `${sign(value)}${money(String(Math.abs(num(value))))}`;
const unit = (uom) => UI.unit(uom).toLowerCase();
/** "a kg", "a piece": the unit a price is for. */
const perUnit = (uom) => (uom ? `a ${unit(uom) === "pcs" ? "piece" : unit(uom)}` : "a unit");

/** The tab's place in the page; empty (so no tab) while the request is a draft or has no quote yet. */
function negotiationHost(r) {
  const quoted = (r.comparison?.quotes_received || 0) > 0 || (r.negotiation?.rounds || []).length > 0;
  if (!quoted || ["draft", "cancelled"].includes(r.status)) return "";
  return `<div class="rfq-tab"><div class="neg" data-negotiation>${UI.loadingState(3, "Loading the price map…")}</div></div>`;
}

// ---- the price map

/** Where a price sits on an item's shared scale, in percent. Placement only: no figure is worked out here. */
function scaleOf(item) {
  const values = [item.plan?.ask, item.plan?.target, item.plan?.walk_away,
    ...item.lanes.flatMap((lane) => [lane.now, lane.first])].filter((v) => v != null).map(num);
  const low = Math.min(...values);
  const high = Math.max(...values);
  const pad = (high - low) * 0.1 || high * 0.05 || 1;
  return (value) => ((num(value) - (low - pad)) / (high - low + 2 * pad)) * 100;
}

function guides(at, plan) {
  if (!plan) return "";
  const target = at(plan.target);
  const last = plan.ask == null ? null : at(plan.ask);
  const paid = last == null ? "" : `<span class="zone" style="left:${last}%;width:${Math.max(target - last, 0)}%"></span>
    <span class="gd last" style="left:calc(${last}% - 1px)"></span>`;
  return `${paid}
    <span class="gd target" style="left:calc(${target}% - 1px)"></span>
    <span class="gd walk" style="left:calc(${at(plan.walk_away)}% - 1px)"></span><span class="ln"></span>`;
}

/** The three reference labels over the map; two close ones lean apart, three close ones lift the middle one. */
function referenceRefs(at, plan) {
  const refs = [["last", "Last paid", plan.ask], ["target", "Target", plan.target], ["walk", "Walk-away", plan.walk_away]]
    .filter(([, , value]) => value != null).map(([key, label, value]) => ({ key, label, value, pos: at(value), side: "" }));
  refs.sort((a, b) => a.pos - b.pos);
  const near = (i) => refs[i + 1] !== undefined && refs[i + 1].pos - refs[i].pos < 24;
  if (refs.length < 3) { if (near(0)) { refs[0].side = "e"; refs[1].side = "s"; } return refs; }
  if (near(0) && near(1)) { refs[0].side = "e"; refs[1].side = "up"; refs[2].side = "s"; }
  else if (near(0)) { refs[0].side = "e"; refs[1].side = "s"; }
  else if (near(1)) { refs[1].side = "e"; refs[2].side = "s"; }
  return refs;
}

function referenceLabels(at, plan) {
  if (!plan) return "";
  return referenceRefs(at, plan).map((ref) => `<span class="rl ${ref.key} ${ref.side}" style="left:${ref.pos}%">${ref.label}<b>${money(ref.value)}</b></span>
    <span class="tk ${ref.key}" style="left:calc(${ref.pos}% - 1px)"></span>`).join("");
}

const dotClass = (lane) => (lane.eligible ? (lane.inside ? "dot in" : "dot") : "dot grey");

/** One lane's dots: the first quote (hollow) joined to the quote now. */
function laneDots(lane, at, title = true) {
  if (!lane.now) return "";
  const now = at(lane.now);
  const tip = title ? ` title="${esc(`${lane.name}: ${money(lane.now)} now`)}"` : "";
  let first = "";
  if (lane.first) {
    const from = at(lane.first);
    first = `<span class="mv" style="left:${Math.min(from, now)}%;width:${Math.abs(from - now)}%"></span>
      <span class="dot first" style="left:${from}%" title="${esc(`${lane.name}: ${money(lane.first)} first quote`)}"></span>`;
  }
  return `${first}<span class="${dotClass(lane)}" style="left:${now}%"${tip}></span>`;
}

/** The "All quotes" strip: every quote on the scale, each with a short name that steps above or below the line. */
function allQuotes(item, at) {
  const slots = ["a1", "b1", "a2", "b2"];
  const last = {};
  return item.lanes.filter((lane) => lane.now).map((lane) => ({ lane, pos: at(lane.now) }))
    .sort((a, b) => a.pos - b.pos).map(({ lane, pos }) => {
      const slot = slots.find((s) => last[s] === undefined || pos - last[s] > 14) || slots[0];
      last[slot] = pos;
      const lead = slot.endsWith("2") ? `<span class="ld ${slot}" style="left:${pos}%"></span>` : "";
      return `${laneDots(lane, at, true)}${lead}<span class="qn ${slot}${lane.eligible ? "" : " g"}" style="left:${pos}%">${esc(lane.short)}</span>`;
    }).join("");
}

function daysLeft(lane) {
  if (lane.days_left == null) return "";
  if (lane.days_left < 0) return '<span class="sm red">expired</span>';
  return `<span class="sm${lane.days_left <= 7 ? " amb" : ""}">${lane.days_left} ${lane.days_left === 1 ? "day" : "days"} left</span>`;
}

/** What the final round came to for a supplier: Award, Can award or Drop (worked out in formulas/negotiation.py). */
function outcomePill(lane) {
  const out = lane.outcome;
  if (!out) return "";
  const tone = { award: "green", can_award: "amber", drop: "red" }[out.kind];
  return `<span class="pill ${tone}" data-neg-outcome="${esc(out.kind)}">${esc(out.label)}</span>`;
}

/** "Next: Pune at ₹941.50" beside a dropped supplier. */
function nextWords(lane) {
  const next = lane.outcome?.next;
  return next ? `Next: ${next.short} at ${money(next.now)}` : "";
}

function laneRow(lane, item, at, last) {
  const cls = `${lane.eligible ? "" : " dim"}${last ? " last" : ""}`;
  const guide = guides(at, item.plan);
  const stateTone = lane.reason ? (lane.reason === "Reply to check" ? "amb" : "") : "";
  const name = `<span class="nm"><span class="tx" title="${esc(lane.name)}">${esc(lane.name)}</span>${lane.is_ask ? '<span class="pill ask" title="Lowest landed quote: the first to ask">Ask</span>' : ""}${outcomePill(lane)}</span>
    <span class="sm ${stateTone}" title="${esc([lane.reason || lane.status, nextWords(lane)].filter(Boolean).join(" · "))}">${esc([lane.reason || lane.status, nextWords(lane)].filter(Boolean).join(" · "))}</span>`;
  const moved = lane.moved
    ? `<span class="v">${absMoney(lane.moved.delta)}</span><span class="sm">${esc(lane.moved.pct)}% · from ${money(lane.first)}</span>`
    : /^Kept/.test(lane.status) ? `<span class="v">No change</span><span class="sm">${esc(lane.status.replace(/^Kept its price in /, ""))}</span>` : "—";
  const gap = lane.gap
    ? `<span class="v ${num(lane.gap.gap) > 0 ? "amb" : "grn"}" title="${esc(`${money(String(Math.abs(num(lane.gap.gap))))} a unit`)}">${absMoney(lane.gap.gap)}</span>
       <span class="sm ${num(lane.gap.gap) > 0 ? "" : "grn"}">${num(lane.gap.gap) > 0 ? `${esc(lane.gap.pct)}% · ${money(lane.gap.value)}` : "within target"}</span>`
    : "—";
  const valid = lane.valid_until
    ? `<span class="v" style="font-weight:400">${esc(UI.listDate(lane.valid_until))}</span>${daysLeft(lane)}` : "—";
  return `<div class="cell c1${cls}">${name}</div>
    <div class="cell map${cls}">${guide}${laneDots(lane, at)}</div>
    <div class="cell r${cls}">${lane.now ? `<span class="v${lane.is_ask ? " b" : ""}">${money(lane.now)}</span>` : "—"}</div>
    <div class="cell r${cls}${lane.moved || /^Kept/.test(lane.status) ? "" : " dim"}">${moved}</div>
    <div class="cell r${cls}${lane.gap ? "" : " dim"}">${gap}</div>
    <div class="cell c c6${cls}${lane.valid_until ? "" : " dim"}">${valid}</div>`;
}

function itemHead(item, many, sendable) {
  const plan = item.plan;
  const q = `${esc(item.qty)} ${esc(unit(item.uom))}`.trim();
  const pill = !plan ? '<span class="pill">No target</span>'
    : item.open ? `<span class="pill amber" title="Best offer ${esc(money(plan.best))} against the target ${esc(money(plan.target))}">${esc(plan.above_pct)}% above target</span>`
      : '<span class="pill green">Within target</span>';
  let facts = "";
  if (plan && item.open) {
    facts = `<div class="fact" title="Best offer less target, on the quantity"><span>Saving at target</span><b class="grn">${money(plan.saving_at_target)}</b></div>
      ${plan.saving_at_ask == null ? "" : `<div class="fact" title="Best offer less last paid, on the quantity"><span>At last paid</span><b>${money(plan.saving_at_ask)}</b></div>`}`;
  } else if (plan?.against_last_paid_pct != null) {
    facts = `<div class="fact"><span>Against last paid</span><b>${esc(plan.against_last_paid_pct)}%</b></div>`;
  }
  let action = "";
  const approval = item.approval;
  if (item.can_draft && approval?.state === "pending" && approval.can_approve) {
    action = `<button type="button" class="btn" data-neg-approve="${esc(approval.proposal_id)}">Approve plan</button>`;
  } else if (item.can_draft && approval?.state === "pending") {
    action = '<span class="pill amber">Waiting for the Manager</span>';
  } else if (item.can_draft) {
    action = `<button type="button" class="btn" data-neg-draft="${esc(item.line)}">Draft negotiation</button>`;
  } else if (approval?.state === "pending" && approval.can_approve) {
    action = `<button type="button" class="btn" data-neg-approve="${esc(approval.proposal_id)}">Approve plan</button>`;
  }
  return `<div class="pm-h"><div class="t">${many ? `<span class="n">${esc(item.line)}</span>` : ""}<b>${esc(item.name)}</b><span class="q">${q}</span></div>
    ${pill}<span class="sp"></span>${facts}${action}</div>`;
}

/** "Basis: last paid, PO-1 12 Nov", "Basis: market index (Copper wire rate, Nov)", "Basis: best other quote, Shree Wires". */
function basisWords(plan) {
  const ref = plan?.basis_ref;
  if (!ref) return "";
  const month = ref.on ? UI.date(ref.on, { short: true }).replace(/^\d+\s*/, "") : "";
  if (plan.target_basis === "last_paid") return `Basis: last paid, ${ref.po_no}${ref.on ? ` ${UI.listDate(ref.on)}` : ""}`;
  if (plan.target_basis === "market") return `Basis: market index (${ref.source}${month ? `, ${month}` : ""})`;
  return `Basis: best other quote, ${ref.name}`;
}

/** The walk-away in words: the most we will pay, or the buyer's own figure with who, when and why. */
function walkWords(plan) {
  const set = plan.walk_away_set;
  if (!set) return "the most we will pay";
  return `changed from ${money(plan.walk_default)} · ${set.by ? `${set.by}, ` : ""}${UI.listDate(set.on)} · ${set.reason}`;
}

/** "Last paid is 120 days old": a warning only, the price is not changed. */
function agedNote(item) {
  const paid = item.last_paid;
  if (!paid?.aged) return "";
  return ` <span class="pill amber" data-neg-aged title="The last price paid is older than ${esc(paid.max_days)} days">Last paid is ${esc(paid.age_days)} days old</span>`;
}

/** The target with its basis and the walk-away under the item's name; the buyer may change the walk-away. */
function planRow(item, canLower) {
  const plan = item.plan;
  if (!plan) return "";
  const lower = canLower && !item.awarded
    ? `<button type="button" class="btn btn-sm" data-neg-lower="${esc(item.line)}" title="Change the walk-away: the target or more">Lower</button>` : "";
  return `<div class="pm-b" data-neg-plan="${esc(item.line)}"><span class="tg" title="${esc(basisWords(plan))}">Target <b>${money(plan.target)}</b> · ${esc(basisWords(plan))}${agedNote(item)}</span>
    <span class="wk"><span>Walk-away <b>${money(plan.walk_away)}</b> · <span title="${esc(walkWords(plan))}">${esc(walkWords(plan))}</span></span>${lower}</span></div>`;
}

/** The inline edit of the walk-away: a price of the target or more, and the reason, both required. */
function lowerForm(item) {
  const plan = item.plan;
  return `<form class="pm-lw" data-neg-lower-form="${esc(item.line)}" novalidate>
    <label>Walk-away ${esc(perUnit(item.uom))}<input type="number" name="price" min="${esc(plan.target)}" step="0.01" inputmode="decimal" required value="${esc(plan.walk_away)}"></label>
    <label class="why">Reason<input type="text" name="reason" maxlength="500" required></label>
    <button type="submit" class="btn btn-primary btn-sm">Save</button><button type="button" class="btn btn-sm" data-neg-lower-cancel>Cancel</button>
    <span class="note" data-neg-lower-note role="status">From ${money(plan.target)}, the target</span></form>`;
}

function itemCard(item, many, canLower = false) {
  const at = scaleOf(item);
  const tall = item.plan && referenceRefs(at, item.plan).some((ref) => ref.side === "up");
  const quoted = item.lanes.filter((lane) => lane.now);
  const out = quoted.filter((lane) => !lane.eligible).length;
  const strip = quoted.length ? `<div class="cell c1 all"><span class="nm">All quotes</span>
      <span class="sm">${quoted.length} ${quoted.length === 1 ? "quote" : "quotes"}${out ? ` · ${out} not eligible` : ""}</span></div>
    <div class="cell map all">${guides(at, item.plan)}${allQuotes(item, at)}</div>
    <div class="cell all"></div><div class="cell all"></div><div class="cell all"></div><div class="cell all c6"></div>` : "";
  const lanes = item.lanes.map((lane, i) => laneRow(lane, item, at, i === item.lanes.length - 1)).join("");
  return `<section class="pm" data-neg-item="${esc(item.line)}">${itemHead(item, many)}${planRow(item, canLower)}
    <div class="pm-g${tall ? " tall" : ""}"><div class="hd c1">Supplier</div><div class="hd map">${referenceLabels(at, item.plan)}</div>
      <div class="hd r">Quote now</div><div class="hd r">Moved</div><div class="hd r">Gap to target</div><div class="hd c c6">Valid until</div>
      ${strip}${lanes}</div></section>`;
}

// ---- the boxes and the rounds

function tiles(data) {
  const t = data.tiles;
  const open = t.open_lines;
  const items = open.length === 1 ? "1 item" : open.length ? `items ${open.join(", ")}` : "nothing above target";
  const some = open.length > 0;
  const tile = ({ label, value, sub, tone = "", title = "" }) => `<div class="kpi${tone ? ` is-${tone}` : ""}" title="${esc(title)}">
    <div class="kpi-label">${esc(label)}</div><div class="kpi-value">${esc(value)}</div><div class="kpi-sub">${esc(sub)}</div></div>`;
  return `<section class="suite-kpi-row" aria-label="Negotiation figures">${[
    { label: "Best offers now", value: some ? money(t.best_offers) : "—", sub: items, title: "The best offer on each item: award here if nobody moves" },
    { label: "At target", value: some ? money(t.at_target) : "—", sub: "each item's target", title: `The lowest of last paid + ${Number(data.tolerance_pct)}%, the market index + ${Number(data.tolerance_pct)}% and the best other quote` },
    { label: "Saving at target", value: some ? money(t.saving_at_target) : "—", tone: some ? "success" : "",
      sub: some && t.above_target_pct ? `${t.above_target_pct}% above target now` : "" },
    { label: "Moved so far", value: t.moved ? absMoney(t.moved) : "—", sub: t.moved ? `round ${t.moved_round ?? 1} · ${t.moved_items} ${t.moved_items === 1 ? "item" : "items"}` : "no round sent yet" },
  ].map(tile).join("")}</section>`;
}

function legend() {
  return `<div class="pm-f"><h2>Price map</h2><span class="sp"></span>
    <span class="k"><i class="d2"></i>Quote now</span><span class="k"><i class="d1"></i>First quote</span>
    <span class="k"><i class="d3"></i>Cannot be awarded</span><span class="k"><i class="z"></i>Last paid to target</span>
    <span class="k">Landed, before GST</span></div>`;
}

function rounds(data) {
  const r = data.rounds;
  const steps = r.steps.map((step) => `<li class="${esc(step.state)}"><span class="mk"></span><div class="bd"><b>${esc(step.label)}</b>
    <span title="${esc(step.detail)}">${esc(step.detail)}</span></div></li>`).join("");
  const rows = r.rows.length ? r.rows.map((row) => `<tr><td class="name">Round ${esc(row.round)}</td><td>${esc(row.name)}</td>
    <td class="c">${esc(row.sent)}</td><td class="c">${esc(row.answered || "—")}</td><td>${esc(row.answer)}</td>
    <td class="c">${row.status === "pending" || row.status === "expired" ? "—" : `${row.moved} of ${row.asked}`}</td>
    <td class="r">${row.moved_value ? absMoney(row.moved_value) : "—"}</td></tr>`).join("")
    : '<tr><td class="empty" colspan="7">No round sent yet.</td></tr>';
  return `<section class="pm"><div class="card-h"><h2>Rounds</h2></div><ol class="rn-t">${steps}</ol>
    <table class="rt"><colgroup><col style="width:100px"><col><col style="width:84px"><col style="width:96px"><col style="width:200px"><col style="width:112px"><col style="width:136px"></colgroup>
    <thead><tr><th>Round</th><th>Supplier</th><th class="c">Sent</th><th class="c">Answered</th><th>Answer</th><th class="c">Items moved</th><th class="r">Moved, landed</th></tr></thead>
    <tbody>${rows}</tbody></table></section>`;
}

function render(host, data) {
  if (!data.items.length || !data.suggested && !data.rounds.rows.length) {
    host.innerHTML = '<p class="neg-empty">Nothing to negotiate on this request.</p>';
    return;
  }
  const many = data.items.length > 1;
  // as the mock: the items still above their target, and those a round has moved (an item met stays, "Within target")
  const shown = data.items.filter((item) => (item.suggested && item.open) || item.lanes.some((lane) => lane.moved));
  const order = [...shown].sort((a, b) => Number(b.open) - Number(a.open) || a.line - b.line);
  host.innerHTML = `${tiles(data)}${legend()}${order.map((item) => itemCard(item, many, data.can_change)).join("")}${rounds(data)}`;
}

// ---- the Draft negotiation panel

function planCells(plan) {
  return `<div class="neg-plan"><div><span>Last paid</span><b>${money(plan.last_paid)}</b></div>
    <div class="t"><span>Target</span><b>${money(plan.target)}</b></div>
    <div class="w"><span>Walk-away</span><b>${money(plan.walk_away)}</b></div>
    <div><span>Their quote now</span><b>${money(plan.their_quote)}</b></div></div>`;
}

function askFields(d) {
  const label = `Price ${perUnit(d.item.uom)}`;
  return `<p class="neg-sends">${esc(d.ask.sends)}</p>
    <div class="neg-saves"><span></span><span>If met, saves <b>${money(d.ask.saves)}</b></span></div>
    <div class="neg-ask">
      <label class="field">${esc(label)}<input type="number" name="price" min="0.01" step="0.01" inputmode="decimal" required value="${esc(d.ask.price)}"></label>
      <label class="field">Freight and packing<select name="freight"><option value="included"${d.ask.freight === "included" ? " selected" : ""}>Included</option>
        <option value="extra"${d.ask.freight === "extra" ? " selected" : ""}>Extra</option></select></label>
      <label class="field">Reply by<input type="date" name="reply_by" required value="${esc(d.ask.reply_by)}"></label>
      <label class="field">Best and final<span class="toggle"><input type="checkbox" name="final"${d.ask.final ? " checked" : ""}> <span>${d.ask.final ? "Yes" : "No"}</span></span></label>
    </div>`;
}

function messageGroup(d) {
  const others = d.supplier.others || [];
  const to = others.length
    ? `<select name="supplier" aria-label="To">${[{ supplier: d.supplier.code, name: d.supplier.name }, ...others].map((s) =>
      `<option value="${esc(s.supplier)}"${s.supplier === d.supplier.code ? " selected" : ""}>${esc(s.name)}</option>`).join("")}</select>`
    : `<b>${esc(d.supplier.name)}</b>`;
  return `<dl class="neg-to"><dt>To</dt><dd>${to}${d.supplier.email ? ` <span>· ${esc(d.supplier.email)}</span>` : ""}</dd>
    <dt>Subject</dt><dd>${esc(d.subject)}</dd></dl>
    <textarea class="neg-message" name="message" aria-label="Message" required>${esc(d.message)}</textarea>`;
}

function approvalGroup(d) {
  const a = d.approval;
  if (!a?.needed) return null;
  const word = a.state === "approved" ? "Approved" : a.state === "pending" ? "Waiting for the Manager" : "Needed";
  return { label: "Manager approval", html: `<p class="neg-gate">${esc(word)}</p>` };
}

function panelHtml(d) {
  const a = d.approval;
  const ask = a?.needed && a.state === "none";
  const wait = a?.needed && a.state === "pending";
  const blocked = d.blocked || "";
  const primary = ask ? "Ask the Manager to approve" : "Send";
  return UI.sidePanel({
    id: "negotiationPanel", title: d.supplier.name, modal: true, form: "negotiationForm", novalidate: true,
    subtitle: esc(`Negotiation · Round ${d.round}${d.last_round ? " · last round" : ""} · ${d.item.name} · ${d.item.qty} ${unit(d.item.uom)}`.trim()),
    amount: d.ask.price, amountNote: `${perUnit(d.item.uom)} · ask`,
    status: '<span class="pill pill-draft">Draft</span>',
    ai: d.drafted_by === "ai" ? "Drafted · check before sending" : "Drafted from a template · check before sending",
    groups: [
      { label: "Your plan · not sent", html: planCells(d.plan) },
      { label: "The ask", html: askFields(d) },
      approvalGroup(d),
      { label: "Message", html: messageGroup(d) },
    ].filter(Boolean),
    footer: UI.panelButtons({
      form: "negotiationForm", primary, disabled: Boolean(wait || blocked), note: blocked || (wait ? "Waiting for the Manager" : ""),
      extra: '<button type="button" class="btn" data-neg-again><i class="ti ti-sparkles" aria-hidden="true"></i> Draft again</button>',
    }),
  });
}

function readAsk(form, line) {
  const v = (name) => form.elements[name];
  return { line, supplier: v("supplier")?.value, freight: v("freight").value, reply_by: v("reply_by").value || null,
    final: v("final").checked, price: v("price").value || null };
}

async function openPanel(view, host, r, line, supplier, opener, keep = null) {
  document.getElementById("negotiationPanel")?.remove();
  const holder = document.createElement("div");
  host.append(holder);
  holder.innerHTML = UI.sidePanel({ id: "negotiationPanel", title: "Draft negotiation", modal: true, body: UI.loadingState(3, "Drafting…") });
  const loading = holder.firstElementChild;
  const close0 = UI.bindPanel(loading, { opener });
  const body = { line, supplier, ...(keep || {}) };
  let res;
  try {
    res = await API.postJSON(`/api/rfqs/${encodeURIComponent(r.id)}/negotiation/draft`, body);
  } catch {
    res = { ok: false, data: {} };
  }
  close0();
  holder.remove();
  if (!host.isConnected) return; // the person went to another page while it drafted
  if (!res.ok) { UI.toast(`${r.id} · ${view.failWords(res, "The draft could not be made.")}`, "error"); return; }
  mountPanel(view, host, r, res.data, opener);
}

function mountPanel(view, host, r, d, opener) {
  const holder = document.createElement("div");
  host.append(holder);
  holder.innerHTML = panelHtml(d);
  const panel = holder.firstElementChild;
  let busy = false;
  const close = UI.bindPanel(panel, { opener, onClose: () => !busy });
  panel.addEventListener("close", () => holder.remove());
  const form = panel.querySelector("form");
  const again = (event, supplier) => {
    const ask = readAsk(form, d.line);
    close();
    holder.remove();
    // best and final changes which price the round sends, so the draft takes the new one
    const price = event?.target?.name === "final" ? null : ask.price;
    void openPanel(view, host, r, d.line, supplier || ask.supplier || d.supplier.code, opener,
      { freight: ask.freight, reply_by: ask.reply_by, final: ask.final, price });
    event?.preventDefault();
  };
  panel.querySelector("[data-neg-again]").onclick = (event) => again(event);
  // the message says the terms, so a change to them drafts it again
  for (const name of ["freight", "reply_by", "final"]) form.elements[name].addEventListener("change", (event) => again(event));
  form.elements.supplier?.addEventListener("change", (event) => again(event, event.target.value));
  form.addEventListener("submit", async (event) => {
    event.preventDefault();
    if (busy) return;
    const note = panel.querySelector("[data-panel-notice]");
    const ask = readAsk(form, d.line);
    const path = `/api/rfqs/${encodeURIComponent(r.id)}/negotiation`;
    if (d.approval?.needed && d.approval.state === "none") {
      busy = true;
      const res = await API.postJSON(`${path}/approval`, { line: d.line, supplier: d.supplier.code });
      busy = false;
      if (!res.ok) { note.textContent = view.failWords(res, "The approval could not be asked for."); return; }
      close();
      UI.toast(`${r.id} · Plan sent to the Manager for approval`, "success");
      await reload(view, host, r);
      return;
    }
    if (!(await UI.confirmAction({ title: `Send to ${d.supplier.name}?`, confirmLabel: "Send",
      message: "The supplier gets this message and a link to answer." }))) return;
    busy = true;
    note.textContent = "";
    const res = await API.postJSON(`${path}/send`, { line: d.line, supplier: ask.supplier || d.supplier.code, price: ask.price,
      freight: ask.freight, reply_by: ask.reply_by, final: ask.final, round: d.round,
      message: form.elements.message.value });
    busy = false;
    if (!res.ok) { note.textContent = view.failWords(res, "The message was not sent."); return; }
    close();
    UI.toast(`${r.id} · Round ${res.data.round} sent to ${d.supplier.name}`, "success");
    const page = host.closest("article.rfq-record")?.parentElement;
    if (page) await view.renderDetail(page, r.id); else await reload(view, host, r);
  });
}

// ---- the tab

async function reload(view, host, r) {
  let data;
  try {
    data = await API.getJSON(`/api/rfqs/${encodeURIComponent(r.id)}/negotiation`);
  } catch {
    host.innerHTML = UI.errorState({ title: "The price map could not load", text: "Try again in a moment." });
    return;
  }
  render(host, data);
  const open = data.items.filter((item) => item.open && item.suggested).length;
  const tab = document.getElementById("rfqTabs-tab-negotiation");
  if (tab && open && !tab.querySelector(".cx-tab-count")) tab.insertAdjacentHTML("beforeend", ` <span class="cx-tab-count">${open}</span>`);
  host.onclick = (event) => {
    const draft = event.target.closest("[data-neg-draft]");
    if (draft) {
      const item = data.items.find((entry) => String(entry.line) === draft.dataset.negDraft);
      void openPanel(view, host, r, item.line, item.ask_supplier, draft);
      return;
    }
    const approve = event.target.closest("[data-neg-approve]");
    if (approve) void approvePlan(view, host, r, approve);
    const lower = event.target.closest("[data-neg-lower]");
    if (lower) openLower(view, host, r, data.items.find((entry) => String(entry.line) === lower.dataset.negLower));
    if (event.target.closest("[data-neg-lower-cancel]")) void reload(view, host, r);
  };
}

function openLower(view, host, r, item) {
  const row = host.querySelector(`[data-neg-plan="${item.line}"] .wk`);
  if (!row) return;
  row.innerHTML = lowerForm(item);
  const form = row.querySelector("form");
  form.elements.price.focus();
  form.addEventListener("submit", async (event) => {
    event.preventDefault();
    const note = form.querySelector("[data-neg-lower-note]");
    const reason = form.elements.reason.value.trim();
    if (!reason) { note.textContent = "Say why the walk-away is changed."; form.elements.reason.focus(); return; }
    const res = await API.postJSON(`/api/rfqs/${encodeURIComponent(r.id)}/negotiation/walk-away`,
      { line: item.line, price: form.elements.price.value, reason });
    if (!res.ok) { note.textContent = view.failWords(res, "The walk-away was not changed."); return; }
    UI.toast(`${r.id} · Walk-away of ${item.name} set to ${money(res.data.walk_away)}`, "success");
    await reload(view, host, r);
  });
}

async function approvePlan(view, host, r, button) {
  button.disabled = true;
  const res = await API.postJSON(`/api/rfqs/${encodeURIComponent(r.id)}/negotiation/approval/${button.dataset.negApprove}/approve`, {});
  if (!res.ok) { button.disabled = false; UI.toast(`${r.id} · ${view.failWords(res, "The plan was not approved.")}`, "error"); return; }
  UI.toast(`${r.id} · Plan approved`, "success");
  await reload(view, host, r);
}

export function install(view) {
  UI.loadStyles("/css/rfq-negotiation.css");
  view.negotiationHost = negotiationHost;
  const wire = view.wire;
  view.wire = function (r) {
    wire.call(this, r);
    const host = document.querySelector("[data-negotiation]");
    if (host) void reload(this, host, r);
  };
}
