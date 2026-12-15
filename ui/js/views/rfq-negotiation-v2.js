/**
 * The Negotiation tab of an RFQ, v2: the owner's flagship design (14 Dec; spec: negotiation-design/spec.md). `rfqs.js` installs
 * it (the older "./rfq-negotiation.js" is kept, with its test, and `install(view)` has the same shape).
 *
 * Everything on the screen is drawn from ONE view-model. `toViewModel(apiResponse)` makes it from today's
 * GET /api/rfqs/{no}/negotiation; the parts today's API does not have are TODO fields, each naming the lane that fills it.
 * Money and quantities are decimal strings, never floats. The few sums the screen needs (the Change the plan preview, a
 * gap to the lead) are done in BigInt, and the real award is checked again by the server.
 *
 * ViewModel {
 *   rfqNo: "RFQ-2627-00067",
 *   stage: { key: "before-r2" | "after-r2",   // after-r2 = the final round has been answered: outcomes show, the plan can be awarded
 *            nextRound: 2, finalRound: 2, awarded: false, canSend: true,
 *            steps: [{ label: "Round 1", state: "done" | "now" | "part" | "todo", detail }] },
 *   sender: { name } | null,                  // signs the round messages
 *   suppliers: [{ id, name, freight: "3000.00" | null }],   // the charges counted once per supplier order (the plan's own figure for the planned suppliers)
 *   approvalLimit: "100000.00" | null,        // the buyer's tier: above it an order goes to the Purchase manager (negotiation GET `approval_limit`)
 *   awardBlocked: "" | "why no plan",         // set when the comparison has no plan (a condition cannot be met): shown instead of the card
 *   figures: [{ key, label, value, sub, tone: "good" | "" }],   // the four top figures; `ticked` and the plan ones are redone live
 *   items: [{
 *     id, lineNo, name, qty: "200", unit: "kg",
 *     limits: { lastPaid: "858.00" | null, target, walkAway,
 *               basis: "Last paid + 2% · PO-2627-00007, 12 Nov" | "",   // which candidate set the target
 *               walkAwayNote: "" | "changed from ₹900.90 · Asha, 14 Dec · Budget",
 *               agedDays: null | 120 },    // the aged last-paid flag from the cost suggestion; the screen says "Last paid is N days old"
 *     suggestion: null                     // null = unknown (not asked or the call failed)
 *               | { status: "none", reason }   // no confirmed recipe, no data: "No market check"
 *               | { status: "ready", line: "Steel +8.0% × 40% = +3.2% · … · Move +4.9%", target, walkAway, sources },
 *               | { status: "applied", line, target, walkAway },   // the buyer took it (recorded; the tab's own target is not changed by it)
 *     savingAtTarget: "4968.00" | null,    // what the lead's price saves if it reaches the target
 *     rows: [{ supplierId, name, short, role: "lead" | "backup" | "dropped" | "no-reply", roleLabel,
 *              first, round1, round2, round2Note,      // prices: the first quote, and the supplier's price after round 1 and after round 2 (null: not answered)
 *              held,                                   // null | { round, price }: a higher price the buyer has still to accept
 *              price,                                  // the quoted unit price before freight (comparison offer net_price); the award uses it, else `current`
 *              current, previous,                      // the price now, and the one before it (the trail on the bar)
 *              gapToTarget, gapToLead,                 // decimal strings, may be negative
 *              outcome: null | "award" | "can-award" | "drop",   // only after the final round
 *              r2Tick: true | false,                   // ticked for the next round by default
 *              canTick, awardable }] }],               // canTick: replied and item still above target; awardable: a usable price
 *   award: null                            // null = the whole-RFQ plan is not known; the card is left out
 *        | { plan: Plan, reason: "one line", beforeTotal: "239300.00" | null (no data yet), approvalLimit,
 *            cheapestPerItem: Plan | null, singleSupplier: { allowed: false, blockedBy: [{ name, why }] } | null },
 * }
 * Plan  { assignments: { itemId: supplierId }, splits?: { itemId: [[supplierId, qty]] } (a line the server shares), orders: [Order], orderCount, goods, freight, total, purchaseManagerCount, buyerCount, managerCount }
 * Order { supplierId, supplierName, items: [{ itemId, name, qty, unit, price, lineTotal, aboveWalkAway }], goods, freight, total,
 *         approver: "buyer" | "purchase-manager" | "manager", approverLabel }
 */
const esc = (value) => escapeHtml(value ?? "");
const money = (value) => UI.money(value, true);
/** A price in a table cell: the number alone (the column says it is rupees). */
const plain = (value) => (value == null ? "—" : money(value).replace("₹", ""));

// ---- decimal arithmetic (BigInt, six places, paise at the end)

const SCALE = 6;
const MICRO = 10n ** BigInt(SCALE);

/** "875.16" to micro-units; null for nothing. */
function micro(value) {
  const parts = /^([+-]?)(\d+)(?:\.(\d+))?$/.exec(String(value ?? "").trim());
  if (!parts) return null;
  const n = BigInt(parts[2] + (parts[3] || "").slice(0, SCALE).padEnd(SCALE, "0"));
  return parts[1] === "-" ? -n : n;
}

/** Micro-units to a string with two places, half up. */
function paise(units) {
  const sign = units < 0n ? "-" : "";
  const abs = units < 0n ? -units : units;
  const cents = (abs + 5000n) / 10000n;
  return `${sign}${cents / 100n}.${String(cents % 100n).padStart(2, "0")}`;
}

export const diff = (a, b) => (micro(a) == null || micro(b) == null ? null : paise(micro(a) - micro(b)));
export const lineTotal = (price, qty) => paise((micro(price) * micro(qty)) / MICRO);
const sum = (values) => paise(values.reduce((total, value) => total + micro(value), 0n));
const cmp = (a, b) => Number(micro(a) - micro(b));

// ---- stage, ticks, asks, messages

export const isFinal = (vm) => vm.stage.key === "after-r2";
const rowKey = (item, row) => `${item.id}:${row.supplierId}`;

/** The round-2 boxes as they start: the lead and the next two cheapest who replied. */
export function defaultTicks(vm) {
  const ticks = {};
  for (const item of vm.items) for (const row of item.rows) ticks[rowKey(item, row)] = Boolean(row.r2Tick && row.canTick);
  return ticks;
}

/** What this round asks of one item: the last price paid in round 1, the target in the final round, else best and final. */
export function askFor(item, vm) {
  const { lastPaid, target } = item.limits;
  const { nextRound, finalRound } = vm.stage;
  if (lastPaid && nextRound < finalRound) return { kind: "last-paid", price: lastPaid };
  if (target) return { kind: "target", price: target };
  return { kind: "best-and-final", price: null };
}

const askWords = (ask) => (ask.price ? `please quote ${money(ask.price)}` : "please send your best and final price");

/**
 * One message per supplier with every item that supplier is ticked for, each with its own ask. A message never holds
 * the walk-away, another supplier's name or price, and not the target before the final round (askFor sees to that).
 */
export function round2Messages(vm, ticks) {
  const round = vm.stage.nextRound;
  const last = round >= vm.stage.finalRound;
  return vm.suppliers.map((supplier) => {
    const lines = [];
    for (const item of vm.items) {
      const row = item.rows.find((r) => r.supplierId === supplier.id);
      if (row && ticks[rowKey(item, row)]) {
        lines.push({ itemId: item.id, name: item.name, qty: item.qty, unit: item.unit, yourPrice: row.current, ask: askFor(item, vm) });
      }
    }
    const text = [`Dear ${supplier.name},`,
      `${last ? "Final round" : `Round ${round}`} for ${vm.rfqNo}, per unit before GST.`,
      ...lines.map((l) => `${l.name} (${l.qty} ${l.unit}): your price ${money(l.yourPrice)}, ${askWords(l.ask)}`),
      `Regards${vm.sender?.name ? `, ${vm.sender.name}` : ""}`].join("\n");
    return { supplierId: supplier.id, supplier: supplier.name, items: lines, text };
  }).filter((message) => message.items.length);
}

// ---- the award plan (a preview: the server checks it again)

const approverLabels = { buyer: "Buyer issues", "purchase-manager": "Purchase manager approves", manager: "Manager approves" };

/** The price of a row for an order: the quoted unit price when the comparison gave it (freight is counted once per order), else the price now. */
const priceOf = (row) => row.price ?? row.current;

/** Who approves an order: the Manager above a walk-away, the Purchase manager above the buyer's limit, else the buyer. */
function approverOf(order, limit) {
  const above = order.items.some((i) => i.aboveWalkAway);
  return above ? "manager" : limit && cmp(order.total, limit) > 0 ? "purchase-manager" : "buyer";
}

/** The suppliers and quantities of one item under `picks`: a split the server planned stays a split while its main supplier is kept. */
function partsOf(vm, item, picks) {
  const supplierId = picks[item.id];
  const split = vm.award?.plan.splits?.[item.id];
  if (split && supplierId === vm.award.plan.assignments[item.id]) return split;
  return supplierId ? [[supplierId, item.qty]] : [];
}

/** The plan for one supplier per item: orders, freight once per order, totals and who approves each. */
export function planPreview(vm, picks) {
  const limit = vm.award?.approvalLimit ?? vm.approvalLimit;
  const bySupplier = new Map();
  for (const item of vm.items) {
    for (const [supplierId, qty] of partsOf(vm, item, picks)) {
      const row = item.rows.find((r) => r.supplierId === supplierId);
      if (!row || priceOf(row) == null) continue;
      const order = bySupplier.get(supplierId) || { supplierId, supplierName: row.name, items: [] };
      order.items.push({ itemId: item.id, name: item.name, qty, unit: item.unit, price: priceOf(row),
        lineTotal: lineTotal(priceOf(row), qty), aboveWalkAway: cmp(priceOf(row), item.limits.walkAway) > 0 });
      bySupplier.set(supplierId, order);
    }
  }
  const orders = [...bySupplier.values()].map((order) => {
    const freight = vm.suppliers.find((s) => s.id === order.supplierId)?.freight || "0.00";
    const goods = sum(order.items.map((i) => i.lineTotal));
    const total = sum([goods, freight]);
    const approver = approverOf({ items: order.items, total }, limit);
    return { ...order, goods, freight, total, approver, approverLabel: approverLabels[approver] };
  }).sort((a, b) => cmp(b.total, a.total));
  const count = (kind) => orders.filter((o) => o.approver === kind).length;
  return { assignments: { ...picks }, splits: vm.award?.plan.splits, orders, orderCount: orders.length, goods: sum(orders.map((o) => o.goods)),
    freight: sum(orders.map((o) => o.freight)), total: sum(orders.map((o) => o.total)),
    purchaseManagerCount: count("purchase-manager"), buyerCount: count("buyer"), managerCount: count("manager") };
}

const samePicks = (vm, a, b) => vm.items.every((item) => a[item.id] === b[item.id]);

/** A changed plan, or any price above a walk-away, needs a written reason. */
export function validatePlanChange(vm, picks, reason) {
  const recommended = vm.award?.plan.assignments || {};
  const above = vm.items.filter((item) => {
    const row = item.rows.find((r) => r.supplierId === picks[item.id]);
    return row != null && priceOf(row) != null && cmp(priceOf(row), item.limits.walkAway) > 0;
  }).map((item) => item.id);
  const changed = !samePicks(vm, picks, recommended);
  const needsReason = changed || above.length > 0;
  if (needsReason && !String(reason ?? "").trim()) {
    return { ok: false, needsReason, above, changed,
      error: above.length ? "Enter the reason for awarding above the walk-away." : "Enter a reason before saving a changed plan." };
  }
  return { ok: true, needsReason, above, changed, error: "" };
}

// ---- the four figures

const orders = (n) => plural(n, "order");
const leadOf = (item) => item.rows.find((row) => row.role === "lead");

/** The figures that move with the screen: the round-2 boxes, and (after the final round) a changed plan. */
export function liveFigures(vm, ui) {
  const ticks = ui.ticks || defaultTicks(vm);
  const plan = ui.custom && vm.award ? planPreview(vm, ui.custom.picks) : null;
  return vm.figures.map((figure) => {
    if (figure.key === "ticked") {
      const messages = round2Messages(vm, ticks);
      const asks = messages.reduce((n, m) => n + m.items.length, 0);
      return { ...figure, value: plural(messages.length, "supplier"), sub: plural(asks, "ask") + " queued" };
    }
    if (!plan) return figure;
    const award = vm.award;
    if (figure.key === "plan-total") return { ...figure, value: plan.total, sub: `${orders(plan.orderCount)} · ${money(plan.freight)} freight` };
    if (figure.key === "saved-vs-before" && award.beforeTotal) {
      return { ...figure, value: diff(award.beforeTotal, plan.total), tone: cmp(award.beforeTotal, plan.total) > 0 ? "good" : "" };
    }
    if (figure.key === "vs-cheapest" && award.cheapestPerItem) {
      const saved = diff(award.cheapestPerItem.total, plan.total);
      return { ...figure, value: saved, tone: cmp(saved, "0") > 0 ? "good" : "" };
    }
    if (figure.key === "approvals") return { ...figure, ...approvalFigure(plan) };
    return figure;
  });
}

/** "1 purchase manager · 1 buyer": who approves the orders of a plan. */
const approvalWords = (plan) => [plan.managerCount ? `${plan.managerCount} manager` : "", plan.purchaseManagerCount ? `${plan.purchaseManagerCount} purchase manager` : "",
  plan.buyerCount ? `${plan.buyerCount} buyer` : ""].filter(Boolean).join(" · ");

/** The same as a figure: the first approver big, the rest under it. */
const approvalFigure = (plan) => {
  const [first = "", ...rest] = approvalWords(plan).split(" · ");
  return { value: first, sub: rest.join(" · ") };
};

/** The four figures worked out from the view-model (the adapter uses it; a server that sends its own figures replaces it). */
export function buildFigures(vm) {
  const award = vm.award;
  const withSum = (key) => sum(vm.items.map((item) => item[key] || "0"));
  if (!isFinal(vm)) {
    const targetGoods = sum(vm.items.map((item) => lineTotal(item.limits.target, item.qty)));
    const savings = vm.items.map((item) => item.savingAtTarget).filter(Boolean);
    return [
      award ? { key: "plan-total", label: "Award plan now", value: award.plan.total, sub: `${orders(award.plan.orderCount)} · ${money(award.plan.freight)} freight`, tone: "" }
        : { key: "plan-total", label: "Best offers now", value: sum(vm.items.filter((i) => leadOf(i)).map((i) => lineTotal(leadOf(i).current, i.qty))), sub: plural(vm.items.length, "item"), tone: "" },
      { key: "goods-at-target", label: "Goods at target", value: targetGoods, sub: "", tone: "" },
      { key: "saving-at-target", label: "Saving if leads reach target", value: withSum("savingAtTarget"), sub: savings.map(money).join(" + "), tone: "good" },
      { key: "ticked", label: `Round ${vm.stage.nextRound} ticked`, value: "", sub: "", tone: "" },
    ];
  }
  if (!award) return [];
  const saved = award.beforeTotal ? diff(award.beforeTotal, award.plan.total) : null;
  const cheaper = award.cheapestPerItem ? diff(award.cheapestPerItem.total, award.plan.total) : null;
  return [
    { key: "plan-total", label: "Award plan total", value: award.plan.total, sub: `${orders(award.plan.orderCount)} · ${money(award.plan.freight)} freight`, tone: "" },
    { key: "saved-vs-before", label: "Saved against before round 2", value: saved, sub: award.beforeTotal ? `From ${money(award.beforeTotal)}` : "", tone: saved && cmp(saved, "0") > 0 ? "good" : "" },
    { key: "vs-cheapest", label: "Saved against cheapest per item", value: cheaper, sub: award.cheapestPerItem ? `${orders(award.cheapestPerItem.orderCount)} ${money(award.cheapestPerItem.total)}` : "", tone: cheaper && cmp(cheaper, "0") > 0 ? "good" : "" },
    { key: "approvals", label: "Approvals", ...approvalFigure(award.plan), tone: "" },
  ];
}

// ---- the adapter: today's GET /api/rfqs/{no}/negotiation to the view-model

const kindOf = (kind) => String(kind || "").replace("_", "-");
const pctWords = (pct) => String(Number(pct));

/** "Last paid + 2% · PO-2627-00007, 12 Nov": which candidate set the target. */
function basisText(plan, tolerancePct) {
  const ref = plan.basis_ref;
  const tolerance = tolerancePct == null ? "" : ` + ${pctWords(tolerancePct)}%`;
  if (plan.target_basis === "last_paid") return `Last paid${tolerance}${ref?.po_no ? ` · ${ref.po_no}${ref.on ? `, ${UI.listDate(ref.on)}` : ""}` : ""}`;
  if (plan.target_basis === "cost_recipe") return `Cost recipe${ref?.on ? ` · ${UI.listDate(ref.on)}` : ""}`;
  if (plan.target_basis === "market") return `Market benchmark${tolerance}${ref?.source ? ` · ${ref.source}` : ""}`;
  if (plan.target_basis === "quote") return `Best other quote${ref?.name ? ` · ${ref.name}` : ""}`;
  return "";
}

function walkNote(plan) {
  const set = plan.walk_away_set;
  return set ? `Changed from ${money(plan.walk_default)} · ${set.by ? `${set.by}, ` : ""}${UI.listDate(set.on)} · ${set.reason}` : "";
}

/** What the lane's status says about its latest answer, in the words of the table. */
function answerNote(lane) {
  if (/^No answer/.test(lane.status || "")) return "No reply";
  if (/^Kept its price/.test(lane.status || "")) return "Did not move";
  return "";
}

const ROLE_WORDS = { lead: "Lead", backup: "Backup", dropped: "Dropped", "no-reply": "No reply" };

function itemRows(item, final, answered) {
  const lanes = item.lanes;
  const priced = lanes.filter((lane) => lane.eligible && lane.now).sort((a, b) => cmp(a.now, b.now) || a.supplier.localeCompare(b.supplier));
  const lead = priced[0];
  return lanes.map((lane) => {
    const rank = priced.indexOf(lane);
    const outcome = final && lane.outcome ? kindOf(lane.outcome.kind) : null;
    let role = "backup";
    if (!lane.now) role = "no-reply";
    else if (rank === 0) role = "lead";
    else if (!lane.eligible || outcome === "drop") role = "dropped";
    const first = lane.first || lane.now;
    const round1 = lane.by_round?.["1"] ?? null;
    const round2 = lane.by_round?.["2"] ?? null;
    return {
      supplierId: lane.supplier, name: lane.name, short: lane.short, role, roleLabel: ROLE_WORDS[role],
      first, round1, round2, held: lane.held || null, round2Note: final || answered ? answerNote(lane) : "",
      current: lane.now, previous: lane.first || null,
      gapToTarget: lane.eligible && lane.now && item.plan ? diff(lane.now, item.plan.target) : null,
      gapToLead: lane.eligible && lane.now && lead ? diff(lane.now, lead.now) : null,
      outcome, r2Tick: rank >= 0 && rank < 3 && item.open && !final, canTick: rank >= 0 && item.open && !final,
      awardable: lane.eligible && Boolean(lane.now), note: lane.eligible ? "" : lane.reason || "",
    };
  }).sort((a, b) => (a.current == null) - (b.current == null) || (b.awardable - a.awardable) || (a.current && b.current ? cmp(a.current, b.current) : 0));
}

// ---- the award plan and the suggestions, from the comparison and the cost-suggestion endpoints

const sumMoney = (...values) => paise(values.reduce((total, value) => total + (micro(value) ?? 0n), 0n));

/** The charges a quote adds once per order, as the comparison lists them (before GST: the plan's own figure replaces it for the planned suppliers). */
const chargesOf = (s) => sumMoney(s.freight, s.packing_forwarding, s.insurance, s.one_off_charge);

/** One plan of the comparison (orders, suppliers, lines) as the screen's Plan. */
function planFrom(raw, ctx) {
  const { items, offers, limit, nameOf } = ctx;
  const byLine = new Map(items.map((item) => [Number(item.lineNo), item]));
  const orders = raw.suppliers.map((supplier) => {
    const lines = supplier.items.map((part) => {
      const item = byLine.get(Number(part.line));
      const price = offers.get(`${part.line}:${supplier.code}`) ?? null;
      return { itemId: String(part.line), name: item?.name ?? nameOf(part.line), qty: part.qty, unit: item?.unit ?? "",
        price, lineTotal: part.value, aboveWalkAway: Boolean(item && price != null && cmp(price, item.limits.walkAway) > 0) };
    });
    const order = { supplierId: supplier.code, supplierName: supplier.name, items: lines, goods: supplier.goods, freight: supplier.charges, total: supplier.total };
    const approver = approverOf(order, limit);
    return { ...order, approver, approverLabel: approverLabels[approver] };
  }).sort((a, b) => cmp(b.total, a.total));
  const count = (kind) => orders.filter((o) => o.approver === kind).length;
  const assignments = {};
  const splits = {};
  for (const [line, parts] of Object.entries(raw.lines || {})) {
    if (!parts.length) continue;
    assignments[line] = [...parts].sort((a, b) => cmp(b.qty, a.qty))[0].supplier;
    if (parts.length > 1) splits[line] = parts.map((part) => [part.supplier, part.qty]);
  }
  return { assignments, splits, orders, orderCount: orders.length, goods: sumMoney(...orders.map((o) => o.goods)),
    freight: sumMoney(...orders.map((o) => o.freight)), total: raw.total, purchaseManagerCount: count("purchase-manager"),
    buyerCount: count("buyer"), managerCount: count("manager") };
}

/**
 * The comparison's `award_plan` (orders/award_plan.py as_json) as vm.award, and the quoted unit price of each supplier
 * on each line (`price`, before freight) and each supplier's charges for the screen's own preview of a changed plan.
 * Nothing is worked out here that the server has: the plan, its reason and its totals are the server's.
 */
function addAwardPlan(vm, comparison, approvalLimit) {
  const plans = comparison?.award_plan;
  if (!plans) return;
  const offers = new Map();
  const lineNames = new Map();
  for (const line of comparison.lines || []) {
    lineNames.set(Number(line.rfq_line_no), line.name);
    for (const offer of line.offers || []) offers.set(`${line.rfq_line_no}:${offer.supplier_code}`, offer.net_price);
  }
  for (const item of vm.items) for (const row of item.rows) row.price = offers.get(`${item.lineNo}:${row.supplierId}`) ?? null;
  const charged = new Map((comparison.suppliers || []).map((s) => [s.code, chargesOf(s)]));
  vm.suppliers = vm.suppliers.map((s) => ({ ...s, freight: charged.get(s.id) ?? s.freight }));
  vm.approvalLimit = approvalLimit ?? null;
  if (!plans.recommended) { vm.awardBlocked = plans.reason || ""; return; }
  const ctx = { items: vm.items, offers, limit: vm.approvalLimit, nameOf: (line) => lineNames.get(Number(line)) ?? `Item ${line}` };
  for (const supplier of plans.recommended.suppliers) {
    const known = vm.suppliers.find((s) => s.id === supplier.code);
    if (known) known.freight = supplier.charges;
  }
  const plan = planFrom(plans.recommended, ctx);
  vm.award = {
    plan, reason: plans.reason || "", beforeTotal: null, approvalLimit: vm.approvalLimit,
    cheapestPerItem: plans.cheapest_per_item ? planFrom(plans.cheapest_per_item, ctx) : null,
    singleSupplier: plans.single ? null : { allowed: false, blockedBy: [] },
  };
}

const NO_CHECK_WORDS = {
  no_recipe: "This item has no cost recipe.", recipe_not_confirmed: "Its cost recipe is not confirmed yet.",
  no_last_paid: "No last price paid is known.", no_data: "No market data was found for its cost drivers.",
};

/** The cost-suggestion endpoint's answer as the item's `suggestion` and its aged flag. */
function suggestionFrom(got, today) {
  if (!got) return { suggestion: null, agedDays: null };
  if (got.status !== "ready") return { suggestion: { status: "none", reason: NO_CHECK_WORDS[got.reason] || "" }, agedDays: null };
  const taken = got.applied && got.applied.target === got.suggested_target && got.applied.walk_away === got.suggested_walk_away;
  const days = got.aged && got.last_paid_date && today ? Math.round((Date.parse(today) - Date.parse(got.last_paid_date)) / 86400000) : null;
  return { agedDays: days,
    suggestion: { status: taken ? "applied" : "ready", line: got.working_line, target: got.suggested_target, walkAway: got.suggested_walk_away,
      sources: (got.sources || []).map((src) => ({ driver: src.driver, title: src.title || src.url || "", url: src.url || "" })) } };
}

/**
 * The negotiation map's prices are landed (the quote's freight and packing shared into each unit). The target and the
 * walk-away are on the net unit price, as the last price paid is (owner, 14 Dec), and freight counts once per supplier
 * order in the plan. So when the comparison gives a lane's net price, the lane is read at that price; its first quote
 * moves by the same charge share (a revision keeps its quote's freight). Without the comparison the lane is as it came.
 */
function netLanes(items, comparison) {
  const net = new Map();
  for (const line of comparison?.lines || []) for (const offer of line.offers || []) net.set(`${line.rfq_line_no}:${offer.supplier_code}`, offer.net_price);
  if (!net.size) return items;
  return items.map((item) => ({ ...item, lanes: item.lanes.map((lane) => {
    const price = net.get(`${item.line}:${lane.supplier}`);
    if (!lane.now || price == null) return lane;
    const share = diff(lane.now, price);
    return { ...lane, now: price, first: lane.first ? diff(lane.first, share) : lane.first };
  }) }));
}

/**
 * Today's GET /api/rfqs/{no}/negotiation to the view-model. With `comparison` (the `comparison` of GET /api/rfqs/{no}) the
 * whole-RFQ award plan is filled in; with `suggestions` (item line to the answer of GET .../lines/{line}/cost-suggestion)
 * each item has its market check. Without them those parts are left out.
 */
export function toViewModel(raw, { sender = null, comparison = null, suggestions = {}, today = null } = {}) {
  const data = { ...raw, items: netLanes(raw.items, comparison) };
  const steps = data.rounds?.steps || [];
  const limit = data.rounds?.limit || 2;
  const final = data.items.some((item) => item.lanes.some((lane) => lane.outcome)) ||
    steps.find((step) => step.label === `Round ${limit}`)?.state === "done";
  const answered = data.tiles?.moved_round ?? 0;
  const planned = new Set(Object.keys(comparison?.award_plan?.recommended?.lines || {}));
  const shown = data.items.filter((item) => item.plan && (item.suggested || item.lanes.some((lane) => lane.moved) || planned.has(String(item.line))));
  const vm = {
    rfqNo: data.rfq,
    stage: { key: final ? "after-r2" : "before-r2", nextRound: data.rounds?.next_round ?? 1, finalRound: limit,
      awarded: data.items.length > 0 && data.items.every((item) => item.awarded), canSend: Boolean(data.can_send && data.rounds?.can_send),
      steps: steps.map((step) => ({ label: step.label, state: step.state, detail: step.detail })) },
    sender: sender?.name ? { name: sender.name } : null,
    suppliers: [], approvalLimit: null, // filled with the award plan (addAwardPlan)
    figures: [],
    items: shown.map((item) => {
      const market = suggestionFrom(suggestions[item.line], today);
      return {
        id: String(item.line), lineNo: item.line, name: item.name, qty: item.qty, unit: UI.unit(item.uom).toLowerCase(),
        limits: { lastPaid: item.plan.ask, target: item.plan.target, walkAway: item.plan.walk_away,
          basis: basisText(item.plan, data.tolerance_pct), walkAwayNote: walkNote(item.plan),
          agedDays: item.last_paid?.aged ? item.last_paid.age_days : market.agedDays },
        suggestion: market.suggestion,
        approval: item.approval?.needed ? { state: item.approval.state, proposalId: item.approval.proposal_id, canApprove: Boolean(item.approval.can_approve) } : null,
        savingAtTarget: item.open ? item.plan.saving_at_target : null,
        rows: itemRows(item, final, answered),
      };
    }),
    award: null, // the whole-RFQ plan (addAwardPlan); null = not known, the card is left out
    canChange: Boolean(data.can_change), // may change a walk-away
    rounds: (data.rounds?.rows || []).map((row) => ({ id: String(row.id), round: row.round, name: row.name, sent: row.sent, answered: row.answered,
      answer: row.answer, status: row.status, replyBy: row.reply_by, lines: row.lines || [], terms: row.terms ? { words: row.terms.words, decision: row.terms.decision || "", needsReason: Boolean(row.terms.needs_reason) } : null,
      canDecide: Boolean(row.can_decide), canRecordLate: Boolean(row.can_record_late) })),
  };
  const seen = new Map();
  for (const item of vm.items) for (const row of item.rows) if (!seen.has(row.supplierId)) seen.set(row.supplierId, { id: row.supplierId, name: row.name, freight: null });
  vm.suppliers = [...seen.values()];
  addAwardPlan(vm, comparison, data.approval_limit);
  vm.figures = buildFigures(vm);
  return vm;
}

// ---- drawing

function scaleFor(item) {
  const values = [item.limits.lastPaid, item.limits.target, item.limits.walkAway,
    ...item.rows.flatMap((row) => [row.first, row.round1, row.round2, row.current])].filter((v) => v != null).map(Number);
  const low = Math.min(...values);
  const high = Math.max(...values);
  const pad = (high - low) * 0.08 || high * 0.05 || 1;
  return { low: low - pad, high: high + pad };
}

/** Where a price sits on the bar, in percent (placement only). */
const place = (scale, value) => Math.round(Math.max(3, Math.min(97, ((Number(value) - scale.low) / (scale.high - scale.low)) * 100)) * 100) / 100;

/** Labels under the bar go on a second or third line when they would run into one another. */
function labelRows(labels) {
  const edges = [];
  return [...labels].sort((a, b) => a.pos - b.pos).map((label) => {
    const half = label.text.length * 0.32;
    const left = Math.max(0, label.pos - half);
    const right = Math.min(100, label.pos + half);
    let row = edges.findIndex((end) => left > end + 1);
    if (row < 0) row = edges.length;
    edges[row] = right;
    return { ...label, row, at: Math.min(100 - half, Math.max(half, label.pos)) };
  });
}

function priceBar(item, final) {
  const scale = scaleFor(item);
  const { lastPaid, target, walkAway } = item.limits;
  const [tp, wp] = [place(scale, target), place(scale, walkAway)];
  const lead = item.rows.find((row) => row.role === "lead");
  const others = item.rows.filter((row) => row.current != null && row !== lead && row.awardable);
  const tone = (row) => (final && row.outcome ? ` is-${row.outcome}` : "");
  const leadAt = lead ? place(scale, lead.current) : null;
  const prevAt = lead && lead.previous != null ? place(scale, lead.previous) : null;
  const trail = prevAt != null && Math.abs(prevAt - leadAt) > 1
    ? `<span class="nb-trail" style="left:${Math.min(prevAt, leadAt)}%;width:${Math.abs(prevAt - leadAt)}%"></span>
       <span class="nb-dot prev" style="left:${prevAt}%" title="Before: ${esc(money(lead.previous))}"></span>` : "";
  const labels = labelRows([
    ...others.map((row) => ({ pos: place(scale, row.current), text: `${row.short || row.name} ${plain(row.current)}` })),
    ...(lastPaid ? [{ pos: place(scale, lastPaid), text: `Last paid ${plain(lastPaid)}` }] : []),
  ]);
  const rowsUsed = labels.reduce((n, l) => Math.max(n, l.row + 1), 1);
  return `<div class="nb-box"><div class="nb-zones">
      <div class="nb-z g" style="width:${tp}%" title="Award up to ${esc(money(target))}">${tp < 18 ? "Award" : `Award ≤ ${esc(plain(target))}`}</div>
      <div class="nb-z a" style="width:${Math.max(0, wp - tp)}%" title="Can award up to ${esc(money(walkAway))}">${wp - tp < 22 ? "Can award" : `Can award ≤ ${esc(plain(walkAway))}`}</div>
      <div class="nb-z r" style="width:${Math.max(0, 100 - wp)}%" title="Drop above ${esc(money(walkAway))}">${100 - wp < 10 ? "" : "Drop"}</div></div>
    <div class="nb-stage" style="height:${34 + 16 * rowsUsed}px">
      <div class="nb-track"><i class="g" style="width:${tp}%"></i><i class="a" style="width:${Math.max(0, wp - tp)}%"></i><i class="r" style="width:${Math.max(0, 100 - wp)}%"></i></div>
      ${lastPaid ? `<span class="nb-tick lp" style="left:${place(scale, lastPaid)}%" title="Last paid ${esc(money(lastPaid))}"></span>` : ""}
      <span class="nb-tick tg" style="left:${tp}%" title="Target ${esc(money(target))}"></span>
      <span class="nb-tick wa" style="left:${wp}%" title="Walk-away ${esc(money(walkAway))}"></span>
      ${trail}${others.map((row) => `<span class="nb-dot other${tone(row)}" style="left:${place(scale, row.current)}%" title="${esc(`${row.name}: ${money(row.current)}`)}"></span>`).join("")}
      ${lead ? `<span class="nb-dot lead${tone(lead)}" style="left:${leadAt}%" title="${esc(`${lead.name}: ${money(lead.current)}`)}"></span>
        <span class="nb-lbl top" style="left:${Math.max(12, Math.min(88, leadAt))}%">${esc(lead.short || lead.name)} ${esc(money(lead.current))} (Lead)</span>` : ""}
      ${labels.map((l) => `<span class="nb-lbl" style="left:${l.at}%;top:${32 + 16 * l.row}px">${esc(l.text)}</span>`).join("")}
    </div></div>`;
}

const ROLE_PILLS = { lead: "pill-received", backup: "pill-sent", dropped: "pill-rejected", "no-reply": "pill-draft" };
const OUTCOME_PILLS = { award: ["pill-approved", "Award"], "can-award": ["pill-waiting", "Can award"], drop: ["pill-rejected", "Drop"] };

/** The outcome of a supplier on an item, as a badge. Drawn only after the final round. */
const outcomeBadge = (outcome) => {
  const [tone, label] = OUTCOME_PILLS[outcome] || [];
  return label ? `<span class="pill pill-no-dot ${tone}" data-neg-outcome="${esc(outcome)}">${label}</span>` : "—";
};

function gapCell(row, final) {
  if (row.gapToTarget == null) return "—";
  const below = cmp(row.gapToTarget, "0") <= 0;
  const tone = below ? "grn" : final && row.outcome === "can-award" ? "amb" : final && row.outcome === "drop" ? "red" : "";
  return `<span class="${tone}">${esc(money(row.gapToTarget))}</span>`;
}

/** A supplier's price after a round; a higher price still to be accepted is shown beside it, marked for the buyer. */
function roundCell(row, n) {
  const price = n === 1 ? row.round1 : row.round2;
  const held = row.held?.round === n ? `<span class="amb" data-neg2-held="${esc(n)}">${esc(plain(row.held.price))}<span class="nb-note">to decide</span></span>` : "";
  return `${price == null && held ? "" : esc(plain(price))}${held}`;
}

function supplierRow(item, row, ctx) {
  const { final, ticks, plan } = ctx;
  const inPlan = plan?.assignments[item.id] === row.supplierId;
  const above = priceOf(row) != null && cmp(priceOf(row), item.limits.walkAway) > 0;
  const ask = askFor(item, ctx.vm);
  const key = rowKey(item, row);
  let next = "—";
  if (!final) next = row.current != null ? (ticks[key] ? `<b>Ask${ask.price ? ` ${esc(plain(ask.price))}` : ""}</b>` : '<span class="mut">Not asked</span>') : "—";
  else if (row.round2 != null) next = `<b>${esc(plain(row.round2))}</b>${row.round2Note ? `<span class="nb-note">${esc(row.round2Note)}</span>` : ""}`;
  const last = final
    ? (inPlan ? `<span class="pill pill-no-dot pill-received">In plan</span>${above ? '<span class="nb-note">Above walk-away · needs Manager</span>' : ""}` : '<span class="mut">—</span>')
    : `<input type="checkbox" class="nb-tick-box" data-neg2-tick="${esc(key)}" ${ticks[key] ? "checked " : ""}${row.canTick ? "" : "disabled "}aria-label="${esc(`Include ${row.name} for ${item.name} in the next round`)}">`;
  return `<tr class="${row.current == null ? "is-quiet" : ""}${inPlan ? " in-plan" : ""}">
    <td><span class="sup">${esc(row.name)}</span>${row.note ? `<span class="nb-note">${esc(row.note)}</span>` : ""}</td>
    <td><span class="pill pill-no-dot ${ROLE_PILLS[row.role]}">${esc(row.roleLabel)}</span></td>
    <td class="r">${esc(plain(row.first))}</td><td class="r">${roundCell(row, 1)}</td><td class="r">${row.held?.round === 2 ? roundCell(row, 2) : next}</td>
    <td class="r">${gapCell(row, final)}</td>
    <td class="r">${row.gapToLead == null ? "—" : cmp(row.gapToLead, "0") === 0 ? '<span class="grn">Lead</span>' : esc(money(row.gapToLead))}</td>
    ${final ? `<td>${outcomeBadge(row.outcome)}</td>` : ""}<td class="c${final ? " plan" : ""}">${last}</td></tr>`;
}

function limitsLine(item) {
  const { lastPaid, target, walkAway } = item.limits;
  return `<div class="nb-limits">${lastPaid ? `<span>Last paid <b>${esc(money(lastPaid))}</b></span>` : ""}
    <span class="t">Target <b>${esc(money(target))}</b></span><span class="w">Walk-away <b>${esc(money(walkAway))}</b></span></div>`;
}

/** Under the head: the target's basis, a walk-away the buyer changed, the aged flag, the suggestion and its button. */
function notesLine(item, ctx) {
  const { basis, walkAwayNote, agedDays } = item.limits;
  const a = item.approval;
  const open = !ctx.vm.stage.awarded;
  const s = item.suggestion;
  const parts = [
    basis ? `<span>Basis: ${esc(basis)}</span>` : "",
    walkAwayNote ? `<span>${esc(walkAwayNote)}</span>` : "",
    a?.state === "pending" ? `<span class="amb">Waiting for the Manager to approve the plan${a.canApprove
      ? ` <button type="button" class="btn btn-sm" data-neg2-approve="${esc(a.proposalId)}">Approve plan</button>` : ""}</span>` : "",
    open && ctx.vm.canChange ? `<button type="button" class="btn btn-sm" data-neg2-walk="${esc(item.id)}" title="Change the walk-away: the target or more">Change walk-away</button>` : "",
    agedDays != null ? `<span class="amb">Last paid is ${esc(plural(agedDays, "day"))} old</span>` : "",
    s?.status === "none" ? `<span class="mut"${s.reason ? ` title="${esc(s.reason)}"` : ""}>No market check</span>` : "",
    s?.status === "applied" ? `<span class="sg">${esc(s.line)} · Suggestion taken: target <b>${esc(money(s.target))}</b>, walk-away <b>${esc(money(s.walkAway))}</b></span>` : "",
    s?.status === "ready" ? `<span class="sg">${esc(s.line)} · Suggested target <b>${esc(money(s.target))}</b>, walk-away <b>${esc(money(s.walkAway))}</b>
      <button type="button" class="btn btn-sm" data-neg2-use-suggestion="${esc(item.id)}">Use suggestion</button></span>` : "",
  ].filter(Boolean);
  return parts.length ? `<div class="nb-notes">${parts.join("")}</div>` : "";
}

function itemCard(item, ctx) {
  const { final, plan, vm } = ctx;
  const planned = plan && vm.suppliers.find((s) => s.id === plan.assignments[item.id]);
  const stat = final ? (planned ? `<span class="nb-stat good">Planned: ${esc(planned.name)}</span>` : "")
    : item.savingAtTarget ? `<span class="nb-stat good">Saving at target ${esc(money(item.savingAtTarget))}</span>` : "";
  const cols = final ? ["15%", "10%", "9%", "9%", "14%", "10%", "9%", "9%", "15%"] : ["20%", "10%", "11%", "11%", "16%", "13%", "10%", "9%"];
  const heads = [["Supplier", ""], ["Role", ""], ["First quote", "r"], ["Round 1", "r"], ["Round 2", "r"], ["Gap to target", "r"], ["Gap to lead", "r"],
    ...(final ? [["Outcome", ""], ["Plan", "c"]] : [[`Round ${vm.stage.nextRound}`, "c"]])];
  return `<section class="nb-item" data-neg2-item="${esc(item.id)}">
    <div class="nb-head"><div class="nb-id"><b>${esc(item.lineNo)}. ${esc(item.name)}</b><span>${esc(item.qty)} ${esc(item.unit)}</span></div>${limitsLine(item)}${stat}</div>
    ${notesLine(item, ctx)}${priceBar(item, final)}
    <table class="nb-tbl"><colgroup>${cols.map((w) => `<col style="width:${w}">`).join("")}</colgroup>
      <thead><tr>${heads.map(([text, cls]) => `<th class="${cls}">${text}</th>`).join("")}</tr></thead>
      <tbody>${item.rows.map((row) => supplierRow(item, row, ctx)).join("")}</tbody></table></section>`;
}

const orderLine = (o) => o.items.map((i) => `${esc(i.name)} (${esc(i.qty)} ${esc(i.unit)} @ ${esc(plain(i.price))})`).join(", ");

function awardCard(ctx) {
  const { vm, plan, ui } = ctx;
  const award = vm.award;
  const custom = Boolean(ui.custom) && !samePicks(vm, ui.custom.picks, award.plan.assignments);
  const title = !isFinal(vm) ? "Award plan if awarded now" : custom ? "Changed award plan" : "Recommended award plan";
  const reason = custom
    ? `Changed from the recommendation (${esc(money(diff(plan.total, award.plan.total).replace("-", "")))} ${cmp(plan.total, award.plan.total) >= 0 ? "more" : "less"}): ${esc(ui.custom.reason)}`
    : esc(award.reason);
  return `<section class="nb-award" data-neg2-plan><div class="nb-award-head"><div class="nb-award-title"><b>${title}</b>
      <span class="pill pill-no-dot pill-received">${esc(orders(plan.orderCount))}</span><b class="tot">${esc(money(plan.total))}</b></div>
      <div class="nb-actions">${actionButtons(ctx)}</div></div>
    ${reason ? `<div class="nb-reason${custom ? " custom" : ""}">${reason}</div>` : ""}
    <table class="nb-tbl award"><colgroup><col style="width:14%"><col style="width:27%"><col style="width:12%"><col style="width:11%"><col style="width:13%"><col style="width:23%"></colgroup>
      <thead><tr><th>Supplier order</th><th>Items</th><th class="r">Goods</th><th class="r">Freight</th><th class="r">Order total</th><th>Approval</th></tr></thead>
      <tbody>${plan.orders.map((o) => `<tr><td><b>${esc(o.supplierName)}</b></td><td class="wrap">${orderLine(o)}</td><td class="r">${esc(money(o.goods))}</td>
        <td class="r">${esc(money(o.freight))}</td><td class="r"><b>${esc(money(o.total))}</b></td>
        <td><span class="pill pill-no-dot ${o.approver === "buyer" ? "pill-approved" : "pill-waiting"}">${esc(o.approverLabel)}</span>${o.items.some((i) => i.aboveWalkAway) ? '<span class="nb-note">Above walk-away · needs Manager</span>' : ""}</td></tr>`).join("")}</tbody></table>
    <div class="nb-award-foot"><span>Goods <b>${esc(money(plan.goods))}</b> · Freight <b>${esc(money(plan.freight))}</b></span><span>Total with freight <b>${esc(money(plan.total))}</b></span></div></section>`;
}

/** Draft the next round before the final answers are in; Change the plan and Award once they are. */
function actionButtons(ctx) {
  const { vm, plan, ui } = ctx;
  if (vm.stage.awarded) return "";
  if (!isFinal(vm)) {
    const n = round2Messages(vm, ui.ticks).length;
    return `<button type="button" class="btn btn-primary" data-neg2-draft ${n && vm.stage.canSend ? "" : "disabled"}>Draft round ${esc(vm.stage.nextRound)} (${esc(plural(n, "supplier"))})</button>`;
  }
  if (!vm.award) return "";
  const changed = Boolean(ui.custom) && !samePicks(vm, ui.custom.picks, vm.award.plan.assignments);
  return `<button type="button" class="btn" data-neg2-change>Change the plan</button>
    <button type="button" class="btn btn-primary" data-neg2-award>${changed ? "Award changed plan" : "Award as planned"} (${esc(plan.orderCount)} ${plan.orderCount === 1 ? "order" : "orders"})</button>`;
}

/** The rounds sent so far, a supplier's change of terms waiting for the buyer, and a late reply to record. */
function roundsCard(vm) {
  if (!vm.rounds?.length) return "";
  const rows = vm.rounds.map((row) => {
    const terms = row.terms
      ? `<div class="nb-note" data-neg2-terms-note="${esc(row.id)}">Asks for ${esc(row.terms.words)}${row.terms.decision ? ` · ${esc(row.terms.decision)}` : ""}${row.canDecide
        ? ` <button type="button" class="btn btn-sm" data-neg2-terms="accept" data-offer="${esc(row.id)}">${row.terms.needsReason ? "Accept price" : "Accept terms"}</button>
          <button type="button" class="btn btn-sm" data-neg2-terms="reject" data-offer="${esc(row.id)}">Reject</button>` : ""}</div>` : "";
    const late = row.canRecordLate ? ` <button type="button" class="btn btn-sm" data-neg2-late="${esc(row.id)}" title="${row.status === "pending" ? "Key in what the supplier told you by phone or email" : `The supplier answered after ${esc(row.replyBy)}`}">Record reply</button>` : "";
    return `<tr><td>Round ${esc(row.round)}</td><td>${esc(row.name)}</td><td>${esc(row.sent)}</td><td>${esc(row.answered || "—")}</td><td class="wrap">${esc(row.answer)}${terms}${late}</td></tr>`;
  }).join("");
  return `<section class="nb-rounds" data-neg2-rounds><div class="nb-award-head"><div class="nb-award-title"><b>Rounds</b></div></div>
    <table class="nb-tbl"><thead><tr><th>Round</th><th>Supplier</th><th>Sent</th><th>Answered</th><th>Answer</th></tr></thead><tbody>${rows}</tbody></table></section>`;
}

const figureCard = (f) => `<div class="kpi${f.tone === "good" ? " is-success" : ""}" data-neg2-figure="${esc(f.key)}">
  <div class="kpi-label">${esc(f.label)}</div><div class="kpi-value">${/^-?\d+(\.\d+)?$/.test(String(f.value)) ? esc(money(f.value)) : esc(f.value ?? "—")}</div><div class="kpi-sub">${esc(f.sub)}</div></div>`;

function stepsStrip(vm) {
  return `<ol class="nb-steps" aria-label="Rounds">${vm.stage.steps.map((s) =>
    `<li class="is-${esc(s.state)}"><i aria-hidden="true"></i><b>${esc(s.label)}</b>${s.detail ? `<span>${esc(s.detail)}</span>` : ""}</li>`).join("")}</ol>`;
}

export function defaultUi(vm) {
  return { ticks: defaultTicks(vm), custom: null };
}

/** The whole tab as html. `ui` is what the buyer has done on the screen: the ticks, and a changed plan. */
export function html(vm, ui = defaultUi(vm)) {
  if (!vm.items.length) return '<p class="neg-empty">Nothing to negotiate on this request.</p>';
  const final = isFinal(vm);
  const plan = vm.award ? (ui.custom && final ? planPreview(vm, ui.custom.picks) : vm.award.plan) : null;
  const ctx = { vm, ui, final, plan, ticks: ui.ticks };
  const figures = liveFigures(vm, ui);
  const blocked = !vm.award && vm.awardBlocked && final ? `<div class="nb-reason custom" data-neg2-blocked>${esc(vm.awardBlocked)}</div>` : "";
  const lone = !vm.award && !final && !vm.stage.awarded ? `<div class="nb-bar">${actionButtons(ctx)}</div>` : "";
  return `${stepsStrip(vm)}${figures.length ? `<section class="nb-figures">${figures.map(figureCard).join("")}</section>` : ""}${lone}${blocked}
    <div class="nb-items">${vm.items.map((item) => itemCard(item, ctx)).join("")}</div>${plan ? awardCard(ctx) : ""}${roundsCard(vm)}`;
}

export function render(host, vm, ui = defaultUi(vm)) {
  host.innerHTML = `<div class="neg2" data-neg2>${html(vm, ui)}</div>`;
}

// ---- the side panels

/** The drafts the panel shows: the server's (one per supplier, from the real draft route) or, with none, the screen's own text. */
const localDrafts = (vm, ticks) => round2Messages(vm, ticks).map((m) => ({ supplierId: m.supplierId, supplier: m.supplier, items: m.items.length, text: m.text, local: true }));

const draftNote = (d) => (d.blocked ? d.blocked : d.approval?.needed && d.approval.state === "pending" ? "Waiting for the Manager"
  : d.approval?.needed && d.approval.state !== "approved" ? "Needs the Manager's approval of the target and walk-away first" : "");

/** Draft round N: one message per supplier. */
export function draftPanelHtml(vm, ticks, drafts = null) {
  const shown = drafts ?? localDrafts(vm, ticks);
  const groups = shown.map((d) => {
    const label = `${d.supplier} · ${plural(d.items, "item")}`;
    if (!d.local) {
      return { label, html: `<div class="nb-msg" data-neg2-message="${esc(d.supplierId)}"><textarea name="message-${esc(d.supplierId)}" rows="9" aria-label="Message to ${esc(d.supplier)}" required>${esc(d.text)}</textarea>
        ${draftNote(d) ? `<p class="nb-note" data-neg2-draft-note>${esc(draftNote(d))}</p>` : ""}</div>` };
    }
    const [greeting, intro, ...rest] = d.text.split("\n");
    const lines = rest.slice(0, d.items);
    return { label, html: `<div class="nb-msg" data-neg2-message="${esc(d.supplierId)}"><p>${esc(greeting)}</p><p>${esc(intro)}</p>
        <ul>${lines.map((line) => `<li>${esc(line)}</li>`).join("")}</ul><p>${esc(rest[d.items])}</p></div>` };
  });
  const asking = shown.some((d) => d.approval?.needed && d.approval.state === "none");
  const waiting = shown.some((d) => d.blocked || (d.approval?.needed && d.approval.state === "pending"));
  return UI.sidePanel({
    id: "negotiationV2Panel", title: `Draft round ${vm.stage.nextRound}`, modal: true, subtitle: esc(vm.rfqNo),
    status: `<span class="pill pill-draft">${esc(plural(shown.length, "message"))}</span>`, groups,
    footer: UI.panelButtons({ primary: asking ? "Ask the Manager to approve" : `Send round ${vm.stage.nextRound} (${shown.length})`, disabled: waiting && !asking,
      note: waiting && !asking ? "Waiting for the Manager" : "" }),
  });
}

/** Record a reply that came after the deadline: how it came, the answer, the revised prices. */
export function lateReplyPanelHtml(vm, row) {
  const names = new Map(vm.items.map((item) => [Number(item.lineNo), item.name]));
  const prices = row.lines.map((line) => `<label class="field">${esc(names.get(Number(line)) || `Item ${line}`)}
    <input type="number" name="p${esc(line)}" min="0.01" step="0.01" inputmode="decimal"></label>`).join("");
  const form = `<label class="field">It came by<select name="how"><option value="email">Email</option><option value="phone">Phone</option><option value="other">Other</option></select></label>
    <label class="field">Answer<select name="action"><option value="revise">Revised prices</option><option value="accept">Accepted our ask</option><option value="decline">Kept its price</option></select></label>
    <div data-neg2-late-prices>${prices}<label class="field">Delivery days<input type="number" name="delivery_days" min="0" max="999" step="1"></label>
      <label class="field">Payment days<input type="number" name="payment_days" min="0" max="365" step="1"></label></div>
    <label class="field">Note<input type="text" name="note" maxlength="500"></label>`;
  return UI.sidePanel({
    id: "negotiationV2Panel", title: `Record the reply of ${row.name}`, modal: true, subtitle: esc(`${vm.rfqNo} · Round ${row.round}`), form: "negotiationV2Form", novalidate: true,
    groups: [{ label: "The reply", html: form }, { label: "Audit", html: `<p class="sp-muted">Entered by you for the supplier${row.status === "pending" ? "" : ` after the deadline of ${esc(row.replyBy)}`}; the audit trail says so.</p>` }],
    footer: UI.panelButtons({ form: "negotiationV2Form", primary: "Record reply" }),
  });
}

/** Accept a supplier's higher price: it replaces the quote still standing, so the buyer says why. */
export function acceptRisePanelHtml(vm, row) {
  const form = `<p class="sp-muted">${esc(row.name)} asks for ${esc(row.terms.words)}. Its earlier quote stays until you accept this.</p>
    <label class="field">Reason<textarea name="note" rows="3" maxlength="500" required></textarea></label>`;
  return UI.sidePanel({
    id: "negotiationV2Panel", title: `Accept the higher price of ${row.name}`, modal: true, subtitle: esc(`${vm.rfqNo} · Round ${row.round}`), form: "negotiationV2Form", novalidate: true,
    groups: [{ label: "Why accept it", html: form }],
    footer: UI.panelButtons({ form: "negotiationV2Form", primary: "Accept the price" }),
  });
}

/** Change the walk-away of one item, with the reason. */
export function walkAwayPanelHtml(vm, item) {
  const form = `<label class="field">Walk-away (a unit)<input type="number" name="price" min="0.01" step="0.01" inputmode="decimal" required value="${esc(item.limits.walkAway)}"></label>
    <label class="field">Reason<textarea name="reason" rows="3" maxlength="500" required></textarea></label>`;
  return UI.sidePanel({
    id: "negotiationV2Panel", title: `Walk-away of ${item.name}`, modal: true, subtitle: esc(vm.rfqNo), form: "negotiationV2Form", novalidate: true,
    groups: [{ label: "The most we will pay", html: form }],
    footer: UI.panelButtons({ form: "negotiationV2Form", primary: "Save walk-away" }),
  });
}

/** Award: the orders that will be made. */
export function awardPanelHtml(vm, plan, reason = "") {
  const groups = plan.orders.map((order, i) => ({
    label: `Order ${i + 1} · ${order.supplierName}`,
    html: UI.panelRows([
      ["Items", `<ul class="nb-lines">${order.items.map((l) => `<li>${esc(l.name)}: ${esc(l.qty)} ${esc(l.unit)} × ${esc(money(l.price))} = <b>${esc(money(l.lineTotal))}</b>${l.aboveWalkAway ? '<span class="nb-note">Above walk-away · needs Manager</span>' : ""}</li>`).join("")}</ul>`],
      ["Freight", esc(money(order.freight))], ["Order total", `<b>${esc(money(order.total))}</b>`],
      ["Approval", esc(order.approverLabel)],
    ]),
  }));
  if (reason) groups.push({ label: "Reason for the change", html: `<p class="sp-value">${esc(reason)}</p>` });
  return UI.sidePanel({
    id: "negotiationV2Panel", title: `Award RFQ (${orders(plan.orderCount)})`, modal: true, subtitle: esc(vm.rfqNo),
    amount: plan.total, amountNote: "with freight", status: `<span class="pill pill-waiting">${esc(approvalWords(plan))}</span>`, groups,
    footer: UI.panelButtons({ primary: `Confirm award (${orders(plan.orderCount)})` }),
  });
}

const optionHtml = (item, row, picked, recommended, freight) => {
  const above = cmp(priceOf(row), item.limits.walkAway) > 0;
  return `<label><input type="radio" name="pick-${esc(item.id)}" value="${esc(row.supplierId)}"${picked ? " checked" : ""}>
    <span><b>${esc(row.name)}</b>${recommended ? ' <span class="pill pill-no-dot pill-received">Recommended</span>' : ""}
      ${above ? ' <span class="pill pill-no-dot pill-waiting">Above walk-away · needs Manager</span>' : ""}
      <span class="sp-muted">${esc(money(priceOf(row)))}${freight ? ` · freight ${esc(money(freight))}` : ""}</span></span></label>`;
};

/** The summary the Change the plan panel redraws on each choice. */
export function changeSummaryHtml(vm, picks) {
  const plan = planPreview(vm, picks);
  const delta = diff(plan.total, vm.award.plan.total);
  return UI.panelRows([
    ["Orders", `${esc(orders(plan.orderCount))}: ${plan.orders.map((o) => `${esc(o.supplierName)} ${esc(money(o.total))}`).join(" · ")}`],
    ["Freight", esc(money(plan.freight))],
    ["Plan total", `<b>${esc(money(plan.total))}</b>${cmp(delta, "0") !== 0 ? ` (${esc(money(delta))} against the recommendation)` : ""}`],
    ["Approvals", esc(approvalWords(plan))],
  ]);
}

/** Change the plan: one supplier per item. Prices above the walk-away can be picked too: they carry a mark and need a reason. */
export function changePanelHtml(vm, picks, reason = "") {
  const recommended = vm.award.plan.assignments;
  const groups = vm.items.map((item) => ({
    label: `${item.lineNo}. ${item.name} · ${item.qty} ${item.unit}`,
    html: `<div class="sp-choices" role="radiogroup">${item.rows.filter((row) => row.awardable && row.current != null).map((row) =>
      optionHtml(item, row, picks[item.id] === row.supplierId, recommended[item.id] === row.supplierId,
        vm.suppliers.find((s) => s.id === row.supplierId)?.freight)).join("")}</div>`,
  }));
  groups.push({ label: "Plan", html: `<div data-neg2-summary>${changeSummaryHtml(vm, picks)}</div>` });
  const check = validatePlanChange(vm, picks, reason);
  groups.push({ label: "Reason", html: `<div data-neg2-reason${check.needsReason ? "" : " hidden"}>
    <textarea name="reason" rows="3" maxlength="500" aria-label="Reason" required>${esc(reason)}</textarea></div>` });
  return UI.sidePanel({
    id: "negotiationV2Panel", title: "Change the award plan", modal: true, subtitle: esc(vm.rfqNo), form: "negotiationV2Form", novalidate: true, groups,
    footer: UI.panelButtons({ form: "negotiationV2Form", primary: "Save plan" }),
  });
}

// ---- the screen: state, events, panels

/**
 * What the buttons do. `stubActions` is what a test or a screen without a server uses; `liveActions` is the same set
 * against the API of one RFQ. Every action answers { ok, error? } (and what it made).
 */
export const stubActions = {
  /** The server's draft of each supplier's message: one per message of round2Messages. */
  draftRound: async (messages) => ({ ok: true, drafts: messages.map((m) => ({ supplierId: m.supplierId, supplier: m.supplier, items: m.items.length, text: m.text })) }),
  /** Sends the drafts (their text may have been edited). */
  sendRound: async (_drafts) => ({ ok: true, stub: true }),
  /** Asks the Manager to approve the target and walk-away of the drafts that need it. */
  askApproval: async (_drafts) => ({ ok: true, stub: true }),
  /** plan = the Plan shown; reason = the written reason of a changed plan or "". */
  award: async (_plan, _reason) => ({ ok: true, stub: true }),
  /** Checks a changed plan before it is shown (picks: item to supplier). */
  savePlan: async (_picks, _reason) => ({ ok: true, stub: true }),
  /** Takes the suggested target and walk-away of an item (itemId = its line). */
  useSuggestion: async (_itemId) => ({ ok: true, stub: true }),
  decideTerms: async (_offerId, _decision, _note) => ({ ok: true, stub: true }),
  recordLate: async (_offerId, _body) => ({ ok: true, stub: true }),
  changeWalkAway: async (_itemId, _price, _reason) => ({ ok: true, stub: true }),
  approvePlan: async (_proposalId) => ({ ok: true, stub: true }),
};

// ---- the buttons, connected to the server

/** The award endpoint's body for a plan: one supplier per line (`choices`), a line the server shares stays shared (`splits`). */
export function awardBody(vm, plan, reason) {
  const planned = vm.award.plan;
  const choices = {};
  const splits = {};
  // lines the tab does not show keep the server's plan
  for (const [line, supplier] of Object.entries({ ...planned.assignments, ...plan.assignments })) {
    const split = planned.splits?.[line];
    if (split && supplier === planned.assignments[line]) splits[line] = split;
    else choices[line] = supplier;
  }
  return { choices, splits, ...(reason ? { reason } : {}) };
}

/** What the server said, in words (a 422 list, a sentence, or the fallback). */
function failWords(res, fallback = "That did not work.") {
  const d = res?.data?.detail ?? res?.data?.error;
  if (Array.isArray(d)) return d.map((x) => x?.msg || String(x)).join("; ") || fallback;
  return d ? String(d) : fallback;
}

/** One POST as { ok, data } or { ok: false, error }. */
async function post(path, body) {
  try {
    const res = await API.postJSON(path, body);
    return res.ok ? { ok: true, data: res.data } : { ok: false, error: failWords(res) };
  } catch {
    return { ok: false, error: "Could not reach the server. Try again." };
  }
}

/** The body of the draft route for one supplier's message: its ticked items, the first one as the opener. */
const draftBody = (message) => ({ line: Number(message.items[0].itemId), lines: message.items.map((i) => Number(i.itemId)), supplier: message.supplierId });

/** What the buttons do against the API of one RFQ. */
export function liveActions(vm) {
  const base = `/api/rfqs/${encodeURIComponent(vm.rfqNo)}`;
  const neg = `${base}/negotiation`;
  return {
    ...stubActions,
    async draftRound(messages) {
      const drafts = [];
      for (const message of messages) {
        const got = await post(`${neg}/draft`, draftBody(message));
        if (!got.ok) return { ok: false, error: `${message.supplier}: ${got.error}` };
        const d = got.data;
        drafts.push({ supplierId: message.supplierId, supplier: message.supplier, items: message.items.length, text: d.message, line: d.line,
          lines: message.items.map((i) => Number(i.itemId)), round: d.round, replyBy: d.ask?.reply_by, freight: d.ask?.freight, final: Boolean(d.ask?.final),
          approval: d.approval, blocked: d.blocked || "" });
      }
      return { ok: true, drafts };
    },
    async sendRound(drafts) {
      const sent = [];
      for (const d of drafts) {
        const got = await post(`${neg}/send`, { line: d.line, lines: d.lines, supplier: d.supplierId, freight: d.freight, reply_by: d.replyBy, final: d.final, round: d.round, message: d.text });
        if (!got.ok) return { ok: false, partial: sent.length > 0, error: `${sent.length ? `Sent to ${sent.join(", ")}. ` : ""}Not sent to ${d.supplier}: ${got.error}` };
        sent.push(d.supplier);
      }
      return { ok: true, message: `${vm.rfqNo} · Round ${vm.stage.nextRound} sent to ${plural(sent.length, "supplier")}` };
    },
    async askApproval(drafts) {
      for (const d of drafts.filter((x) => x.approval?.needed && x.approval.state === "none")) {
        const got = await post(`${neg}/approval`, { line: d.line, lines: d.lines, supplier: d.supplierId });
        if (!got.ok) return { ok: false, error: `${d.supplier}: ${got.error}` };
      }
      return { ok: true, message: `${vm.rfqNo} · Plan sent to the Manager for approval` };
    },
    async award(plan, reason) {
      const got = await post(`${base}/award`, awardBody(vm, plan, reason));
      if (!got.ok) return got;
      const waiting = got.data?.status === "waiting" || got.data?.status === "award_proposed";
      return { ok: true, ...(waiting ? { message: `${vm.rfqNo} · The award waits for approval (a price above the walk-away goes to the Manager)` } : {}) };
    },
    async savePlan(picks, _reason) {
      // the server's own check of a plan: a supplier's minimum order or all-or-none condition refuses it here, before the buyer sees it
      const body = awardBody(vm, planPreview(vm, picks), "");
      const got = await post(`${base}/award/preview`, { choices: body.choices, splits: body.splits });
      if (!got.ok) return got;
      return got.data?.conditions?.length ? { ok: false, error: got.data.conditions.join("; ") } : { ok: true };
    },
    useSuggestion: (itemId) => post(`${base}/lines/${encodeURIComponent(itemId)}/cost-suggestion/apply`, {}),
    decideTerms: async (offerId, decision, note = "") => {
      const got = await post(`${neg}/offers/${encodeURIComponent(offerId)}/terms`, { decision, ...(note ? { note } : {}) });
      return got.ok ? { ...got, message: `${vm.rfqNo} · ${note ? "Higher price" : "Terms"} ${decision === "accept" ? "accepted: the revised quote is in" : "rejected: the last quote stays"}` } : got;
    },
    recordLate: (offerId, body) => post(`${neg}/offers/${encodeURIComponent(offerId)}/late-reply`, body),
    changeWalkAway: (itemId, price, reason) => post(`${neg}/walk-away`, { line: Number(itemId), price, reason }),
    approvePlan: (proposalId) => post(`${neg}/approval/${encodeURIComponent(proposalId)}/approve`, {}),
  };
}

function openPanel(host, markup, opener) {
  document.getElementById("negotiationV2Panel")?.remove();
  const holder = document.createElement("div");
  host.append(holder);
  holder.innerHTML = markup;
  const panel = holder.firstElementChild;
  const close = UI.bindPanel(panel, { opener });
  panel.addEventListener("close", () => holder.remove());
  return { panel, close };
}

export function mount(host, vm, actions = stubActions, reload = null) {
  const ui = defaultUi(vm);
  const paint = () => render(host, vm, ui);
  const done = async (result, words, close) => {
    if (!result.ok) {
      UI.toast(result.error || "That did not work.", "error");
      if (result.partial && reload) { close?.(); await reload(); } // some messages did go: show what changed
      return false;
    }
    close?.();
    UI.toast(result.message || words, "success");
    if (reload) await reload();
    return true;
  };
  const draft = async (opener) => {
    opener.disabled = true;
    const got = await actions.draftRound(round2Messages(vm, ui.ticks));
    opener.disabled = false;
    if (!got.ok) { UI.toast(got.error || "The drafts could not be made.", "error"); return; }
    const drafts = got.drafts;
    const { panel, close } = openPanel(host, draftPanelHtml(vm, ui.ticks, drafts), opener);
    panel.querySelector("[data-panel-primary]").onclick = async (event) => {
      event.target.disabled = true;
      const edited = drafts.map((d) => ({ ...d, text: panel.querySelector(`[name="message-${CSS.escape(d.supplierId)}"]`)?.value ?? d.text }));
      const asking = edited.some((d) => d.approval?.needed && d.approval.state === "none");
      const ok = asking ? await done(await actions.askApproval(edited), `${vm.rfqNo} · Plan sent to the Manager for approval`, close)
        : await done(await actions.sendRound(edited), `${vm.rfqNo} · Round ${vm.stage.nextRound} sent to ${plural(edited.length, "supplier")}`, close);
      if (!ok) event.target.disabled = false;
    };
  };
  const formPanel = (markup, opener, submit, notice = "That was not saved.") => {
    const { panel, close } = openPanel(host, markup, opener);
    const form = panel.querySelector("form");
    const note = panel.querySelector("[data-panel-notice]");
    form.addEventListener("submit", async (event) => {
      event.preventDefault();
      const result = await submit(form);
      if (!result.ok) { if (note) note.textContent = result.error || notice; return; }
      close();
      UI.toast(result.message || `${vm.rfqNo} · Saved`, "success");
      if (reload) await reload();
    });
    return { panel, form };
  };
  const late = (button) => {
    const row = vm.rounds?.find((r) => r.id === button.dataset.neg2Late);
    if (!row) return;
    const { form } = formPanel(lateReplyPanelHtml(vm, row), button, async (f) => {
      const action = f.elements.action.value;
      const entered = Object.fromEntries(row.lines.map((line) => [line, f.elements[`p${line}`].value]).filter(([, v]) => v));
      if (action === "revise" && Object.keys(entered).length !== row.lines.length) return { ok: false, error: "Enter the revised price of every item." };
      const days = (name) => (action === "revise" && f.elements[name].value ? { [name]: Number(f.elements[name].value) } : {});
      const result = await actions.recordLate(row.id, { action, prices: action === "revise" ? entered : {}, how: f.elements.how.value, note: f.elements.note.value, ...days("delivery_days"), ...days("payment_days") });
      return result.ok ? { ...result, message: `${vm.rfqNo} · Reply of ${row.name} recorded` } : result;
    });
    const prices = form.querySelector("[data-neg2-late-prices]");
    form.elements.action.onchange = () => { prices.hidden = form.elements.action.value !== "revise"; };
  };
  const walk = (button) => {
    const found = vm.items.find((i) => i.id === button.dataset.neg2Walk);
    if (!found) return;
    formPanel(walkAwayPanelHtml(vm, found), button, async (f) => {
      const reason = f.elements.reason.value.trim();
      if (!reason) return { ok: false, error: "Say why the walk-away is changed." };
      const result = await actions.changeWalkAway(found.id, f.elements.price.value, reason);
      return result.ok ? { ...result, message: `${vm.rfqNo} · Walk-away of ${found.name} changed` } : result;
    });
  };
  const terms = async (button) => {
    const decision = button.dataset.neg2Terms;
    const row = vm.rounds?.find((r) => r.id === button.dataset.offer);
    if (decision === "accept" && row?.terms?.needsReason) {
      formPanel(acceptRisePanelHtml(vm, row), button, async (f) => {
        const note = f.elements.note.value.trim();
        if (!note) return { ok: false, error: "Say why the higher price is accepted." };
        const result = await actions.decideTerms(row.id, "accept", note);
        return result.ok ? { ...result, message: `${vm.rfqNo} · Higher price of ${row.name} accepted` } : result;
      });
      return;
    }
    if (decision === "reject" && !(await UI.confirmAction({ title: "Reject this answer?", confirmLabel: "Reject",
      message: "The supplier's answer is not used: its last quote stays as it was.", danger: true }))) return;
    button.disabled = true;
    if (!(await done(await actions.decideTerms(button.dataset.offer, decision), `${vm.rfqNo} · Terms ${decision}ed`))) button.disabled = false;
  };
  const award = (opener) => {
    const plan = ui.custom ? planPreview(vm, ui.custom.picks) : vm.award.plan;
    const { panel, close } = openPanel(host, awardPanelHtml(vm, plan, ui.custom?.reason || ""), opener);
    panel.querySelector("[data-panel-primary]").onclick = async (event) => {
      event.target.disabled = true;
      const ok = await done(await actions.award(plan, ui.custom?.reason || ""), `${vm.rfqNo} · Award sent: ${orders(plan.orderCount)}`, close);
      if (!ok) event.target.disabled = false;
    };
  };
  const change = (opener) => {
    const picks = { ...(ui.custom?.picks || vm.award.plan.assignments) };
    const { panel, close } = openPanel(host, changePanelHtml(vm, picks, ui.custom?.reason || ""), opener);
    const form = panel.querySelector("form");
    const notice = panel.querySelector("[data-panel-notice]");
    form.addEventListener("change", (event) => {
      if (event.target.type === "radio") picks[event.target.name.replace("pick-", "")] = event.target.value;
      panel.querySelector("[data-neg2-summary]").innerHTML = changeSummaryHtml(vm, picks);
      panel.querySelector("[data-neg2-reason]").hidden = !validatePlanChange(vm, picks, "x").needsReason;
      notice.textContent = "";
    });
    form.addEventListener("submit", async (event) => {
      event.preventDefault();
      const reason = form.elements.reason.value.trim();
      const check = validatePlanChange(vm, picks, reason);
      if (!check.ok) { notice.textContent = check.error; form.elements.reason.focus(); return; }
      const result = await actions.savePlan(picks, reason);
      if (!result.ok) { notice.textContent = result.error || "The plan was not saved."; return; }
      ui.custom = check.changed || check.above.length ? { picks: { ...picks }, reason } : null;
      close();
      paint();
    });
  };
  host.onclick = (event) => {
    const hit = (selector) => event.target.closest(selector);
    if (hit("[data-neg2-draft]")) void draft(hit("[data-neg2-draft]"));
    else if (hit("[data-neg2-late]")) late(hit("[data-neg2-late]"));
    else if (hit("[data-neg2-walk]")) walk(hit("[data-neg2-walk]"));
    else if (hit("[data-neg2-terms]")) void terms(hit("[data-neg2-terms]"));
    else if (hit("[data-neg2-approve]")) {
      const button = hit("[data-neg2-approve]");
      button.disabled = true;
      void actions.approvePlan(button.dataset.neg2Approve).then(async (res) => { if (!(await done(res, `${vm.rfqNo} · Plan approved`))) button.disabled = false; });
    }
    else if (hit("[data-neg2-award]")) award(hit("[data-neg2-award]"));
    else if (hit("[data-neg2-change]")) change(hit("[data-neg2-change]"));
    else if (hit("[data-neg2-use-suggestion]")) {
      const button = hit("[data-neg2-use-suggestion]");
      button.disabled = true;
      void actions.useSuggestion(button.dataset.neg2UseSuggestion).then(async (res) => { if (!(await done(res, `${vm.rfqNo} · Suggestion applied`))) button.disabled = false; });
    }
  };
  host.onchange = (event) => {
    const box = event.target.closest("[data-neg2-tick]");
    if (!box) return;
    ui.ticks[box.dataset.neg2Tick] = box.checked;
    paint();
    host.querySelector(`[data-neg2-tick="${box.dataset.neg2Tick}"]`)?.focus();
  };
  paint();
}

// ---- the tab

function negotiationHost(r) {
  const quoted = (r.comparison?.quotes_received || 0) > 0 || (r.negotiation?.rounds || []).length > 0;
  if (!quoted || ["draft", "cancelled"].includes(r.status)) return "";
  return `<div class="rfq-tab"><div class="neg neg-v2" data-negotiation>${UI.loadingState(3, "Loading the negotiation…")}</div></div>`;
}

/** The comparison of the RFQ (the award plan is in it): fresh, or the one the page already has. */
async function loadComparison(r) {
  try {
    return (await API.getJSON(`/api/rfqs/${encodeURIComponent(r.id)}`)).comparison ?? null;
  } catch {
    return r.comparison ?? null;
  }
}

/** The cost suggestion of each item still open (line to answer); an item whose call fails has none. */
async function loadSuggestions(r, data) {
  const open = data.items.filter((item) => item.plan && !item.awarded);
  const found = await Promise.all(open.map((item) =>
    API.getJSON(`/api/rfqs/${encodeURIComponent(r.id)}/lines/${encodeURIComponent(item.line)}/cost-suggestion`).catch(() => null)));
  return Object.fromEntries(open.map((item, i) => [item.line, found[i]]));
}

async function reload(view, host, r) {
  let data;
  try {
    data = await API.getJSON(`/api/rfqs/${encodeURIComponent(r.id)}/negotiation`);
  } catch {
    host.innerHTML = UI.errorState({ title: "The negotiation could not load", text: "Try again in a moment." });
    return;
  }
  const [comparison, suggestions] = await Promise.all([loadComparison(r), loadSuggestions(r, data)]);
  const sender = typeof Auth !== "undefined" && Auth.me ? { name: Auth.me.display_name } : null;
  const vm = toViewModel(data, { sender, comparison, suggestions, today: typeof businessToday === "function" ? businessToday() : null });
  mount(host, vm, liveActions(vm), () => reload(view, host, r));
}

/** Same shape as rfq-negotiation.js `install`: the merge points rfqs.js here. */
export function install(view) {
  UI.loadStyles("/css/rfq-negotiation-v2.css");
  view.negotiationHost = negotiationHost;
  const wire = view.wire;
  view.wire = function (r) {
    wire.call(this, r);
    const host = document.querySelector("[data-negotiation]");
    if (host) void reload(this, host, r);
  };
}
