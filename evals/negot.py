"""Shared set-up, oracle and the routes for the negotiation and award evals E357-E366 (owner decisions, 14 Dec 2026).

Written from the spec alone (`negotiation-design/spec.md`), never from the implementation; on 14 Dec the routes and field names
below were pointed at the real code (the block that follows). Everything here is either set-up (a company, an RFQ with several
items, the planted last prices paid), plumbing (the buyer's calls, the supplier's answers), or the independent oracle:
an award-plan solver that tries every assignment of items to suppliers in whole paise (`best_plans`), the spec's limits
(`target_of`, `walk_away_of`) and the message audit (`audit_message`).

Prices are per unit, NET of discount and WITHOUT freight or packing, before GST (owner, 14 Dec): the target, the walk-away, the last
paid and every offer are compared on that basis; freight counts once per supplier order, only in a plan's totals. The oracle never
adds freight to a unit price.

A missing route or field stops the eval with ONE finding that names the constant to change (`Missing`), never a chain of
KeyErrors; a refusal by the platform that the case cannot get past is one finding too (`Refused`).
"""

import datetime as dt
import re
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from decimal import ROUND_HALF_UP, Decimal
from itertools import product
from typing import Any

import aif
import g9
import lib
from g9 import Apex, js
from sqlalchemy import text

# =====================================================================================================================
# THE ROUTES AND FIELDS (one block: change a name here, nowhere else). Every route below was read from the code of the
# worktrees w7-award (award plan, award gate), w7-recipe (cost recipe, suggestion) and w7-neg (negotiation rounds) on 14 Dec 2026.
# =====================================================================================================================
NEG_PAGE = "/api/rfqs/{rfq}/negotiation"  # GET -> items[].plan{ask,target,walk_away,target_basis}, items[].lanes[], rounds.rows[]
AWARD = "/api/rfqs/{rfq}/award"  # POST {choices:{line:supplier}, reason}
QUOTES = "/api/rfqs/{rfq}/quotes"  # POST one quote revision per call (the buyer records a first quote this way)
INVITEES = "/api/rfqs/{rfq}/invitees"
# The award plan is part of the comparison the RFQ page reads: GET /api/rfqs/{no} -> comparison.award_plan
# (orders/award_plan.py `as_json`: recommended, single (None = no single supplier allowed), mix, cheapest_per_item, ...).
AWARD_PLAN = "/api/rfqs/{rfq}"
AWARD_PREVIEW = "/api/rfqs/{rfq}/award/preview"  # POST {choices} -> above_walk_away[], decider, conditions[]
# A round is one message to ONE supplier (no whole-RFQ draft route): `draft_round` / `send_round` below make a round of them.
ROUND_DRAFT = "/api/rfqs/{rfq}/negotiation/draft"  # POST {line, lines, supplier, freight} -> {round, last_round, items[], message, approval}
ROUND_SEND = "/api/rfqs/{rfq}/negotiation/send"  # POST {line, lines, supplier, freight, reply_by, message, round}
ROUND_ASK_APPROVAL = "/api/rfqs/{rfq}/negotiation/approval"  # POST {line, lines, supplier}: the Manager approves target and walk-away
ROUND_APPROVE = "/api/rfqs/{rfq}/negotiation/approval/{proposal}/approve"  # POST (the approver the `po` rows name)
# The supplier answers from its portal link; the eval does what the portal route does (negotiations.respond), see `supplier_reply`.
# The buyer records a reply that came after the deadline, and decides on changed delivery or payment days:
REPLY_RECORD = "/api/rfqs/{rfq}/negotiation/offers/{offer}/late-reply"  # POST {action, prices, delivery_days, payment_days, how, note}
CHANGE_DECIDE = (
    "/api/rfqs/{rfq}/negotiation/offers/{offer}/terms"  # POST {decision: accept|reject}
)
RECIPE_PROPOSE = "/api/cost-recipes/item/{item}/propose"  # POST: the model drafts a recipe, kept as proposed
RECIPE_CONFIRM = "/api/cost-recipes/item/{item}/confirm"  # POST {drivers:[{name,share}], fixed_share}
SUGGESTION = "/api/rfqs/{rfq}/lines/{line}/cost-suggestion"  # GET what is kept this week (no model asked)
SUGGESTION_CHECK = "/api/rfqs/{rfq}/lines/{line}/cost-suggestion/check"  # POST the market check now (the search runs)
SUGGESTION_USE = (
    "/api/rfqs/{rfq}/lines/{line}/cost-suggestion/apply"  # POST the buyer's click
)
# The web search goes through `Gateway.search` (driver_move.find calls it); (module, dotted name) so an eval can fake it.
WEB_SEARCH_HOOK = ("p2p.ai_steps.gateway", "Gateway.search")

# fields of the answers
F_MESSAGES, F_SUPPLIER, F_BODY, F_ITEMS = (
    "messages",
    "supplier",
    "message",
    "items",
)  # of the round draft `draft_round` builds
F_TICKED, F_LINE, F_ASK, F_ROUND, F_FINAL = (
    "ticked",
    "line",
    "price",
    "round",
    "final",
)  # an item of a panel: ticked, line, its ask
F_REC, F_CHEAP, F_SINGLE = "recommended", "cheapest_per_item", "single"
# an order of a plan is a supplier: {code, name, goods, charges, total, items:[{line, qty, value}]}; the API names no approver
# (the screen works it out from the buyer's tier: `approval_limit` on the negotiation GET)
F_ORDERS, F_PLAN_SUPPLIER, F_TOTAL, F_FREIGHT, F_APPROVER, F_ORDER_LINES = (
    "suppliers",
    "code",
    "total",
    "charges",
    "approver",
    "items",
)
F_ROLE = "role"  # TODO(w7-neg): the spec's lane roles (Lead, Backup, Dropped, No reply) are not in the negotiation answer yet (lanes have is_ask, tick, outcome)
# fields of the quote body for the supplier's own limits and terms
Q_MIN_ORDER, Q_ALL_OR_NONE, Q_PAYMENT_DAYS = (
    "min_order_value",
    "all_or_none",
    "payment_days",
)
# words the screen must show. The first two are drawn by the screen (ui/js/views/rfq-negotiation-v2.js), the API carries
# `above_walk_away` and `decider` (award/preview); the market check is the API's status 'no_market_check'.
ABOVE_WALK_AWAY = "Above walk-away"
NEEDS_MANAGER = "needs Manager"
EX_WORKS_REASON = "ex works: not comparable with a delivered price"  # formulas/benchmarks.py BASIS_REASON
NO_MARKET_CHECK = "no_market_check"  # cost_suggestion.suggest: status; the screen says 'No market check'
# =====================================================================================================================

CENT = Decimal("0.01")
Check = g9.Check


class Missing(Exception):
    """A route or field of the feature that this build does not have (yet)."""

    def __init__(self, const: str, detail: str) -> None:
        super().__init__(f"{const}: {detail}")
        self.const = const


class Refused(Exception):
    """The platform refused a step the case cannot go on without (its reason is the finding)."""


class Setup(Exception):
    """The company could not be put in the state the case needs: the case says nothing about the feature."""


def D(value: Any) -> Decimal:
    return Decimal(str(value).replace(",", "").replace("₹", "").strip())


def paise(value: Decimal) -> Decimal:
    return value.quantize(CENT, rounding=ROUND_HALF_UP)


def inr(value: Any) -> str:
    """Rupees in Indian grouping with paise: 239300 -> '2,39,300.00'."""
    whole, _, frac = f"{D(value).quantize(CENT):f}".partition(".")
    sign, whole = ("-", whole[1:]) if whole.startswith("-") else ("", whole)
    head, tail = whole[:-3], whole[-3:]
    groups = []
    while len(head) > 2:
        groups.insert(0, head[-2:])
        head = head[:-2]
    if head:
        groups.insert(0, head)
    return f"{sign}{','.join([*groups, tail])}.{frac}"


# ---- the spec's limits (section 1), the oracle ------------------------------------------------------------------------
def target_of(last_paid: Decimal, tolerance_pct: Decimal = Decimal(2)) -> Decimal:
    return paise(last_paid * (100 + tolerance_pct) / 100)


def walk_away_of(last_paid: Decimal, walk_pct: Decimal = Decimal(5)) -> Decimal:
    return paise(last_paid * (100 + walk_pct) / 100)


def target_with_quotes(last_paid: Decimal, quotes: Iterable[Decimal]) -> Decimal:
    """Section 1: the target is the LOWEST of its candidates. Here two: last paid + 2%, and the best OTHER quote as quoted (net
    unit price): the cheapest quote that is not the lead's, when there are at least two quotes."""
    ordered = sorted(quotes)
    return (
        min(target_of(last_paid), ordered[1])
        if len(ordered) > 1
        else target_of(last_paid)
    )


def suggestion_of(
    last_paid: Decimal, shares_and_moves: Iterable[tuple[Decimal, Decimal]]
) -> tuple[Decimal, Decimal, Decimal]:
    """Section 2 in code: move = sum(share x change); target = last paid x (1+move) x 1.02, walk-away x 1.05; one rounding,
    half up, at the end. Returns (move as a fraction, target, walk-away)."""
    move = sum(
        (share / 100 * change / 100 for share, change in shares_and_moves), Decimal(0)
    )
    base = last_paid * (1 + move)
    return move, paise(base * Decimal("1.02")), paise(base * Decimal("1.05"))


def outcome_of(price: Decimal, target: Decimal, walk: Decimal) -> str:
    """Section 3: at or below the target is Award, above it but within the walk-away Can award, above that Drop."""
    return "award" if price <= target else "can_award" if price <= walk else "drop"


@dataclass
class Offer:
    """One supplier's current quote: a price per item line, the freight of its one order, and its own limits."""

    prices: dict[int, Decimal]
    freight: Decimal = Decimal(0)
    min_order: Decimal | None = None
    all_or_none: bool = False


@dataclass
class Plan:
    assign: dict[int, str]
    total: Decimal
    orders: dict[
        str, Decimal
    ]  # supplier -> order value before GST, freight counted once


def best_plans(
    offers: dict[str, Offer],
    qty: dict[int, Decimal],
    walk: dict[int, Decimal],
    *,
    max_suppliers: int = 3,
    only_within_walk_away: bool = True,
) -> list[Plan]:
    """Every allowed whole-RFQ plan (section 4), cheapest first: each item to one supplier that quoted it (inside the item's
    walk-away), at most 3 suppliers, each supplier's freight once, a supplier's minimum order value (goods value, before
    freight) and its all-items-or-none respected. Ties: fewer suppliers first."""
    lines = sorted(qty)
    options = [
        [
            s
            for s, o in offers.items()
            if ln in o.prices
            and (not only_within_walk_away or o.prices[ln] <= walk[ln])
        ]
        for ln in lines
    ]
    plans: list[Plan] = []
    for combo in product(*options):
        used = sorted(set(combo))
        if not used or len(used) > max_suppliers:
            continue
        goods = {
            s: paise(
                sum(
                    (
                        offers[s].prices[ln] * qty[ln]
                        for ln, sup in zip(lines, combo, strict=True)
                        if sup == s
                    ),
                    Decimal(0),
                )
            )
            for s in used
        }
        ok = True
        for s in used:
            o = offers[s]
            if o.min_order is not None and goods[s] < o.min_order:
                ok = False
            won = {ln for ln, sup in zip(lines, combo, strict=True) if sup == s}
            if o.all_or_none and won != set(o.prices):
                ok = False
        if ok:
            orders = {s: paise(goods[s] + offers[s].freight) for s in used}
            plans.append(
                Plan(
                    dict(zip(lines, combo, strict=True)),
                    sum(orders.values(), Decimal(0)),
                    orders,
                )
            )
    return sorted(plans, key=lambda p: (p.total, len(p.orders)))


def recommend(
    offers: dict[str, Offer], qty: dict[int, Decimal], walk: dict[int, Decimal]
) -> tuple[Plan | None, Plan | None, Plan | None]:
    """Section 4: (recommended, best single supplier, best mix). One supplier unless a mix saves at least 2% over the best
    single supplier (exactly: (single - mix) x 100 >= single x 2), or no single supplier is allowed."""
    plans = best_plans(offers, qty, walk)
    singles = [p for p in plans if len(p.orders) == 1]
    mixes = [p for p in plans if len(p.orders) > 1]
    single = singles[0] if singles else None
    mix = mixes[0] if mixes else None
    if single is None:
        return mix, None, mix
    if mix is not None and (single.total - mix.total) * 100 >= single.total * 2:
        return mix, single, mix
    return single, single, mix


def cheapest_per_item(
    offers: dict[str, Offer], qty: dict[int, Decimal], walk: dict[int, Decimal]
) -> Plan:
    """Each item to its own cheapest quote inside the walk-away, whatever it does to the number of orders."""
    assign = {
        ln: min(
            (
                s
                for s, o in offers.items()
                if ln in o.prices and o.prices[ln] <= walk[ln]
            ),
            key=lambda s: offers[s].prices[ln],
        )
        for ln in sorted(qty)
    }
    used = sorted(set(assign.values()))
    orders = {
        s: paise(
            sum(
                (
                    offers[s].prices[ln] * qty[ln]
                    for ln, sup in assign.items()
                    if sup == s
                ),
                Decimal(0),
            )
            + offers[s].freight
        )
        for s in used
    }
    return Plan(assign, sum(orders.values(), Decimal(0)), orders)


# ---- reading answers --------------------------------------------------------------------------------------------------
def route_missing(resp: Any) -> bool:
    """FastAPI's own unknown-route 404 says exactly 'Not Found'; the app's own 404s say 'Not found' or more. 405 is a missing route."""
    return resp.status_code == 405 or (
        resp.status_code == 404 and js(resp).get("detail") == "Not Found"
    )


def call(
    co: Apex, who: str, method: str, path: str, const: str, body: Any = None, **kw: Any
) -> Any:
    r = co.call(co.who(who), method, path, body, **kw)
    if route_missing(r):
        raise Missing(
            const, f"{method} {path} answered {r.status_code}: the route does not exist"
        )
    return r


def need(node: Any, key: str, const: str, where: str = "the answer") -> Any:
    if not isinstance(node, dict) or key not in node or node[key] is None:
        raise Missing(
            const,
            f"{where} has no '{key}' (has {sorted(node) if isinstance(node, dict) else type(node).__name__})",
        )
    return node[key]


def deep_text(node: Any) -> str:
    """Every string and number in a JSON answer, joined: for 'does the screen say ...'."""
    if isinstance(node, dict):
        return " ".join(deep_text(v) for v in node.values())
    if isinstance(node, list):
        return " ".join(deep_text(v) for v in node)
    return "" if node is None else str(node)


def figure(text_: str, value: Any) -> bool:
    """Is this price written in the text (2,39,300.00 or 239300.00 or 875.16), not as a part of a longer number?"""
    v = D(value).quantize(CENT)
    forms = {f"{v:f}", inr(v), f"{v:,f}"}
    return any(re.search(rf"(?<![\d.,]){re.escape(f)}(?!\d)", text_) for f in forms)


@dataclass
class PlanView:
    total: Decimal
    orders: dict[str, dict[str, Any]]  # supplier -> {"total", "approver", "freight"}
    lines: dict[int, str]


def plan_of(resp: Any) -> dict[str, Any]:
    """The award plan out of the RFQ page's answer (comparison.award_plan)."""
    body = js(resp)
    comparison = need(body, "comparison", "AWARD_PLAN", "the RFQ page")
    return need(comparison, "award_plan", "AWARD_PLAN", "the comparison")  # type: ignore[no-any-return]


def plan_answer(co: Apex, rfq: str) -> dict[str, Any]:
    r = call(co, "Buyer", "GET", AWARD_PLAN.format(rfq=rfq), "AWARD_PLAN")
    if r.status_code != 200:
        raise Missing(
            "AWARD_PLAN", f"the RFQ page answered {r.status_code} {r.text[:200]}"
        )
    return plan_of(r)


def single_allowed(answer: dict[str, Any]) -> bool:
    """Some one supplier can take everything (the award plan's `single` is a plan; None says no one can)."""
    return answer.get(F_SINGLE) is not None


def read_plan(answer: dict[str, Any], key: str) -> PlanView:
    node = need(answer, key, f"F_REC/F_CHEAP ({key!r})", "the award plan")
    total = paise(D(need(node, F_TOTAL, "F_TOTAL", f"plan {key}")))
    orders: dict[str, dict[str, Any]] = {}
    lines: dict[int, str] = {}
    for o in need(node, F_ORDERS, "F_ORDERS", f"plan {key}"):
        sup = str(need(o, F_PLAN_SUPPLIER, "F_PLAN_SUPPLIER", "an order of the plan"))
        orders[sup] = {
            "total": paise(D(need(o, F_TOTAL, "F_TOTAL", "an order of the plan"))),
            "approver": str(o.get(F_APPROVER) or ""),
            "freight": D(o[F_FREIGHT]) if o.get(F_FREIGHT) is not None else None,
        }
        for item in o.get(F_ORDER_LINES) or []:
            lines[int(item[F_LINE] if isinstance(item, dict) else item)] = sup
    return PlanView(total, orders, lines)


# ---- the company ------------------------------------------------------------------------------------------------------
@dataclass
class Scene:
    co: Apex
    rfq: str
    lines: dict[str, int]  # item code -> rfq line number
    qty: dict[int, Decimal]
    last_paid: dict[int, Decimal | None]
    box: Any
    suppliers: list[str]
    planted: str = "2026-11-02"
    mails: dict[int, list[dict[str, Any]]] = field(
        default_factory=dict
    )  # round -> mails the round sent
    drafts: dict[int, Any] = field(
        default_factory=dict
    )  # round -> the draft the platform proposed

    def page(self) -> dict[str, Any]:
        return self.co.get(self.co.who("Buyer"), NEG_PAGE.format(rfq=self.rfq))

    def item(self, code: str) -> dict[str, Any]:
        page = self.page()
        return next(i for i in page["items"] if i["line"] == self.lines[code])

    def walk(self) -> dict[int, Decimal]:
        return {
            ln: walk_away_of(lp) for ln, lp in self.last_paid.items() if lp is not None
        }

    def target(self) -> dict[int, Decimal]:
        return {
            ln: target_of(lp) for ln, lp in self.last_paid.items() if lp is not None
        }


def make_rfq(
    co: Apex,
    items: list[tuple[str, int, str | None]],
    invited: list[str],
    names: dict[str, str] | None = None,
    box: Any = None,
) -> Scene:
    """One quotation request with all the items on its lines, sent to exactly `invited`; each item's last price paid at the
    plant planted (as the owner, `PO-E7-n`, one order dated 2 Nov 2026, a received order of SUP-003) unless it is None.
    The items are made the way the stock-level run makes them: a min/max plan, one run (it groups the items into one request,
    which needs no approval when the system makes it), the buyer sources it. Item names may be changed (as the owner)."""
    co.autopilot_off()
    co.selection_by_total_cost()
    # The tab negotiates an item only when it is an A item, a line worth the line minimum or an RFQ worth the RFQ minimum
    # (settings negotiation_line_value 50,000 and negotiation_rfq_value 5,00,000). The spec's worked RFQ and these small ones
    # are all negotiated, so the RFQ minimum is set to Re 1: every RFQ qualifies. (Real gap or owner call: see the report.)
    aif.set_org(co, "negotiation_rfq_value", "1")
    buyer = co.who("Buyer")
    codes = [c for c, _, _ in items]
    with lib.owner_session(co.slug) as s:
        for code, qty, _ in items:
            on_hand = co.one(
                "select coalesce(sum(on_hand), 0) from stock_level where item_code = :i",
                i=code,
            )
            s.execute(
                text(
                    "update item_location set reorder_policy = 'minmax', reorder_point = :p, safety_stock = 0, min_qty = :p, max_qty = :m where item_code = :i"
                ),
                {"p": on_hand + 1, "m": on_hand + qty, "i": code},
            )
        s.commit()
    before = {r[0] for r in co.q("select no from request")}
    run = co.call(buyer, "POST", "/api/replenishment/run", {"dry_run": False})
    if run.status_code != 200:
        raise Setup(f"the stock-level run answered {run.status_code} {run.text[:200]}")
    co.work()
    with lib.owner_session(co.slug) as s:
        s.execute(
            text(
                "update item_location set reorder_policy = 'none' where item_code = any(:c)"
            ),
            {"c": codes},
        )
        s.commit()
    made = {
        r[0]: sorted(
            x[1]
            for x in co.q(
                "select request_no, item_code from request_line where request_no = :r",
                r=r[0],
            )
        )
        for r in co.q(
            "select distinct request_no from request_line where item_code = any(:c)",
            c=codes,
        )
        if r[0] not in before
    }
    together = [no for no, lines in made.items() if set(codes) <= set(lines)]
    if not together:
        raise Setup(f"the stock-level run did not put {codes} in one request: {made}")
    sourced = co.call(buyer, "POST", f"/api/requisitions/{together[0]}/source", {})
    rfqs = js(sourced).get("rfqs") or []
    if len(rfqs) != 1:
        raise Setup(
            f"sourcing {together[0]} made {rfqs} ({sourced.status_code} {sourced.text[:200]})"
        )
    rfq = str(rfqs[0])
    co.work()
    r = co.call(buyer, "POST", INVITEES.format(rfq=rfq), {"suppliers": invited})
    if r.status_code != 200:
        raise Setup(
            f"inviting {invited} to {rfq} answered {r.status_code} {r.text[:200]}"
        )
    # The platform asks a supplier only for the items it has a price or an order for. The spec's suppliers all quote every
    # item they like, so the buyer here asks every invited supplier for every line (planted as the owner: empty = every line).
    with lib.owner_session(co.slug) as s:
        s.execute(text("update rfq_supplier set line_nos = null where rfq_no = :r"), {"r": rfq})
        s.commit()
    for pid, payload in co.q(
        "select id, payload::text from proposal where action = 'rfq.send' and status = 'pending'"
    ):
        if rfq in payload:
            co.call(buyer, "POST", f"/api/admin/proposals/{pid}/approve", {})
    co.work()
    rows = co.q(
        "select item_code, line_no, uom, qty from rfq_line where rfq_no = :r", r=rfq
    )
    lines = {str(c): int(n) for c, n, _, _ in rows}
    uom = {str(c): u for c, _, u, _ in rows}
    if set(lines) != set(codes) or sorted(co.invited(rfq)) != sorted(invited):
        raise Setup(
            f"{rfq} has lines {lines} and suppliers {co.invited(rfq)}, wanted {codes} and {invited}"
        )
    qty = {lines[c]: D(q) for c, _, _, q in rows}
    for code, wanted, _ in items:
        if qty[lines[code]] != Decimal(wanted):
            raise Setup(f"{rfq} line for {code} is {qty[lines[code]]}, wanted {wanted}")
    last: dict[int, Decimal | None] = {}
    with lib.owner_session(co.slug) as s:
        for n, (code, _, paid) in enumerate(items, 1):
            last[lines[code]] = D(paid) if paid else None
            if names and code in names:
                s.execute(
                    text("update item set name = :n where code = :c"),
                    {"n": names[code], "c": code},
                )
            if not paid:
                continue
            when = dt.datetime(2026, 11, 2, 10, 0, tzinfo=dt.UTC)
            po = f"PO-E7-{rfq[-5:]}-{n}"
            s.execute(
                text(
                    "insert into po (no, supplier_code, ship_to_location, created_at, approved_at, sent_at, taxable, total, status) values (:n, 'SUP-003', 'PLT-CKN', :d, :d, :d, 100, 118, 'received')"
                ),
                {"n": po, "d": when},
            )
            s.execute(
                text(
                    "insert into po_line (po_no, line_no, item_code, qty, uom, unit_price, gst_rate, taxable, status, source) values (:n, 1, :i, 10, :u, :p, 18, 100, 'received', 'award')"
                ),
                {"n": po, "i": code, "u": uom[code], "p": paid},
            )
        s.commit()
    return Scene(co, rfq, lines, qty, last, box, list(invited))


def enter(
    co: Apex,
    sc: Scene,
    supplier: str,
    prices: dict[str, str | None],
    freight: str = "0",
    *,
    days: int = 5,
    path: str = QUOTES,
    extra: dict[str, Any] | None = None,
    line_extra: dict[str, Any] | None = None,
    who: str = "Buyer",
) -> Any:
    """The buyer records a supplier's quote or reply: a complete revision (every item the supplier prices), by item code."""
    rows = [
        {
            "rfq_line_no": sc.lines[code],
            "unit_price": str(p),
            "discount_pct": "0",
            "gst_rate": "18",
            "delivery_days": days,
            **(line_extra or {}),
        }
        for code, p in prices.items()
        if p is not None
    ]
    body = {
        "supplier_code": supplier,
        "valid_until": "2026-12-31",
        "freight": freight,
        "lines": rows,
        **(extra or {}),
    }
    return co.call(co.who(who), "POST", path.format(rfq=sc.rfq), body)


def enter_ok(
    co: Apex,
    sc: Scene,
    supplier: str,
    prices: dict[str, str | None],
    freight: str = "0",
    **kw: Any,
) -> None:
    r = enter(co, sc, supplier, prices, freight, **kw)
    if r.status_code != 200:
        raise Setup(
            f"{supplier}'s quote on {sc.rfq} answered {r.status_code} {r.text[:200]}"
        )


def _ask(
    co: Apex, sc: Scene, path: str, const: str, supplier: str, lines: list[int], *, platform_ticks: bool = False,
    **more: Any,
) -> Any:  # fmt: skip
    """One call about one supplier's message. `lines` are the items ticked (the first opens the panel); with `platform_ticks`
    none are sent and the platform ticks its own default items (the opener is always one of them)."""
    body = {
        "line": lines[0], "lines": [] if platform_ticks else lines, "supplier": supplier,
        "freight": "extra",  # an ask is a net unit price: the supplier's freight is charged beside it
        **more,
    }  # fmt: skip
    return call(co, "Buyer", "POST", path.format(rfq=sc.rfq), const, body)


def round_ticks(page: dict[str, Any], everyone: bool) -> dict[str, list[int]]:
    """Which items each supplier is asked about, read off the Negotiation page: every item it quoted (round 1 asks each
    supplier for the last price paid) or the items it is ticked for (the lead and the next two cheapest)."""
    out: dict[str, list[int]] = {}
    for item in page["items"]:
        if not item.get("suggested") or not item.get("open") or item.get("awarded"):
            continue
        for lane in item["lanes"]:
            if lane.get("eligible") and (everyone or lane.get("tick")):
                out.setdefault(str(lane["supplier"]), []).append(int(item["line"]))
    return out


def draft_round(co: Apex, sc: Scene) -> dict[str, Any]:
    """The next round as the platform proposes it, one panel per supplier (there is no draft of a whole round): the answer is
    {round, final, messages:[{supplier, message, items:[{line, ticked, price, kind}]}]}. Round 1 is every item of every
    supplier that quoted it; later rounds are the platform's own default ticks (`lines` left empty). A supplier with
    nothing ticked has a message with an empty body and its items unticked."""
    page = sc.page()
    first = not sc.drafts
    wanted = round_ticks(page, everyone=first)
    messages: list[dict[str, Any]] = []
    rounds: set[int] = set()
    last = False
    kinds: set[str] = set()
    for sup in dict.fromkeys(
        str(lane["supplier"])
        for i in page["items"]
        for lane in i["lanes"]
        if lane.get("eligible")
    ):
        lines = wanted.get(sup)
        if not lines:
            unticked = [
                {F_LINE: int(i["line"]), F_TICKED: False, F_ASK: None}
                for i in page["items"]
                if any(x["supplier"] == sup and x.get("eligible") for x in i["lanes"])
            ]
            messages.append({F_SUPPLIER: sup, F_BODY: "", F_ITEMS: unticked})
            continue
        r = _ask(
            co, sc, ROUND_DRAFT, "ROUND_DRAFT", sup, lines, platform_ticks=not first
        )
        if r.status_code != 200:
            raise Refused(
                f"the draft for {sup} on lines {lines} answered {r.status_code} {r.text[:200]}"
            )
        d = js(r)
        panel = need(d, F_ITEMS, "F_ITEMS", "a round panel")
        if d.get("blocked"):
            raise Refused(f"the draft for {sup} is blocked: {d['blocked']}")
        rounds.add(int(d[F_ROUND]))
        last = last or bool(d.get("last_round"))
        kinds |= {str(x.get("kind")) for x in panel if x.get(F_TICKED)}
        messages.append(
            {
                F_SUPPLIER: sup,
                F_BODY: d["message"],
                F_ITEMS: panel,
                "approval": d.get("approval"),
            }
        )
    if not rounds:
        raise Refused(
            "no supplier can be asked about any item: "
            + deep_text([i["lanes"] for i in page["items"]])[:200]
        )
    if len(rounds) > 1:
        raise Refused(
            f"the suppliers' panels are for different rounds: {sorted(rounds)}"
        )
    return {
        F_ROUND: rounds.pop(),
        F_FINAL: last or kinds == {"best_final"},
        F_MESSAGES: messages,
    }


def default_ticks(draft: dict[str, Any]) -> dict[str, list[int]]:
    return {
        str(m[F_SUPPLIER]): [
            int(i[F_LINE]) for i in m[F_ITEMS] if i.get(F_TICKED, True)
        ]
        for m in draft[F_MESSAGES]
        if any(i.get(F_TICKED, True) for i in m[F_ITEMS])
    }


def _approve_plans(
    co: Apex, sc: Scene, supplier: str, lines: list[int], panel: dict[str, Any]
) -> None:
    """An item whose best offer is above the buyer's band needs the Manager's approval of its target and walk-away before the
    message can go: the buyer asks, the approver the `po` rows name (the Manager) approves."""
    if (
        not (panel.get("approval") or {}).get("needed")
        or panel["approval"].get("state") == "approved"
    ):
        return
    asked = _ask(co, sc, ROUND_ASK_APPROVAL, "ROUND_ASK_APPROVAL", supplier, lines)
    if asked.status_code != 200:
        raise Refused(
            f"asking the Manager to approve the plan answered {asked.status_code} {asked.text[:200]}"
        )
    pending = co.q(
        "select id from proposal where action = 'rfq.negotiation_plan' and status = 'pending' and payload->>'rfq_no' = :r",
        r=sc.rfq,
    )
    for (pid,) in pending:
        done = call(
            co,
            "Manager",
            "POST",
            ROUND_APPROVE.format(rfq=sc.rfq, proposal=pid),
            "ROUND_APPROVE",
            {},
        )
        if done.status_code != 200:
            raise Refused(
                f"the Manager approving plan {pid} answered {done.status_code} {done.text[:200]}"
            )


def send_round(
    co: Apex, sc: Scene, ticks: dict[str, list[int]] | None = None
) -> list[dict[str, Any]]:
    """Draft the next round, send it (to the default ticks unless given: one message to each supplier with every item ticked
    for it), and return the mails it sent."""
    d = draft_round(co, sc)
    n = int(d.get(F_ROUND) or len(sc.drafts) + 1)
    sc.drafts[n] = d
    mark = len(sc.box.sent)
    for sup, lines in (ticks if ticks is not None else default_ticks(d)).items():
        if not lines:
            continue
        drafted = _ask(
            co, sc, ROUND_DRAFT, "ROUND_DRAFT", sup, lines
        )  # the message for exactly these items
        if drafted.status_code != 200:
            raise Refused(
                f"the message to {sup} on lines {lines} answered {drafted.status_code} {drafted.text[:200]}"
            )
        panel = js(drafted)
        need(panel, F_BODY, "F_BODY", "a round panel")
        _approve_plans(co, sc, sup, lines, panel)
        r = _ask(
            co, sc, ROUND_SEND, "ROUND_SEND", sup, lines,
            reply_by=panel["ask"]["reply_by"], message=panel[F_BODY], round=n,
        )  # fmt: skip
        if r.status_code != 200:
            raise Refused(
                f"sending round {n} to {sup} answered {r.status_code} {r.text[:200]}"
            )
    co.work()
    sc.mails[n] = list(sc.box.sent[mark:])
    return sc.mails[n]


def supplier_reply(
    co: Apex, sc: Scene, supplier: str, prices: dict[str, str | None], *, delivery_days: int | None = None,
    payment_days: int | None = None,
) -> int:  # fmt: skip
    """The supplier answers its open counter-offer from its link, the way the portal route does (negotiations.respond, as
    the supplier's service actor): the prices it gives for the items it was asked about (by item code), or a decline when
    they are its current prices. Returns the counter-offer's id."""
    from p2p.formulas.calendar import business_now
    from p2p.orders import quotes
    from p2p.platform.sod import Actor
    from p2p.sourcing import negotiations

    rows = co.qd(
        "select id, targets, base_quote_no from rfq_counter_offer where rfq_no = :r and supplier_code = :s "
        "and response is null order by round desc, id desc limit 1",
        r=sc.rfq,
        s=supplier,
    )
    if not rows:
        raise Setup(f"{supplier} has no open counter-offer on {sc.rfq} to answer")
    offer = rows[0]
    asked = [int(k) for k in offer["targets"]]
    code_of = {v: k for k, v in sc.lines.items()}
    now = {
        int(r["rfq_line_no"]): D(r["unit_price"])
        for r in co.qd(
            "select rfq_line_no, unit_price from quote_line where quote_no = :q",
            q=offer["base_quote_no"],
        )
    }
    given = {
        ln: D(prices[code_of[ln]])
        for ln in asked
        if prices.get(code_of[ln]) is not None
    }
    if len(given) != len(asked):
        raise Setup(
            f"{supplier}'s answer lacks a price for some asked item: asked {asked}, given {sorted(given)}"
        )
    same = (
        all(given[ln] == now[ln] for ln in asked)
        and delivery_days is None
        and payment_days is None
    )
    answer = negotiations.Answer(
        action="decline" if same else "revise", prices={} if same else given, delivery_days=delivery_days,
        payment_days=payment_days,
    )  # fmt: skip
    contact = co.qd(
        "select id, email from supplier_contact where supplier_code = :s order by id limit 1",
        s=supplier,
    )[0]
    try:
        quote_no = negotiations.respond(
            co.db, sc.rfq, supplier, int(offer["id"]), answer, Actor("service", f"supplier-portal:{supplier}"),
            business_now(), address=contact["email"], contact=int(contact["id"]),
        )  # fmt: skip
    except (
        negotiations.NegotiationError,
        quotes.QuoteError,
        quotes.QuoteInputError,
    ) as exc:
        co.db.rollback()
        raise Setup(f"{supplier}'s answer to {sc.rfq} was refused: {exc}") from None
    co.db.commit()
    if quote_no:
        quotes.after_portal_quote(co.db, sc.rfq)
    return int(offer["id"])


def open_offer(co: Apex, sc: Scene, supplier: str) -> dict[str, Any]:
    """The supplier's latest counter-offer on the RFQ (id, round, reply_by, status)."""
    rows = co.qd(
        "select id, round, reply_by, response, terms_decision from rfq_counter_offer where rfq_no = :r and supplier_code = :s "
        "order by round desc, id desc limit 1",
        r=sc.rfq,
        s=supplier,
    )
    if not rows:
        raise Setup(f"{supplier} has no counter-offer on {sc.rfq}")
    return rows[0]


def terms_changes(page: dict[str, Any]) -> list[dict[str, Any]]:
    """The delivery or payment changes waiting for the buyer: the rounds' rows that are in review (row id = the offer's id)."""
    return [
        r
        for r in (page.get("rounds") or {}).get("rows", [])
        if r.get("status") == "review"
    ]


def gate_limits(sc: Scene, target: bool = True) -> None:
    """Precondition: every item's last paid, target and walk-away are the spec's (section 1), else one set-up finding.
    `target=False` leaves the target out: a quote at or under last paid + 2% is itself a candidate for it (the best other quote)."""
    page = sc.page()
    for code, ln in sc.lines.items():
        lp = sc.last_paid[ln]
        item = next((i for i in page.get("items", []) if i["line"] == ln), None)
        if item is None or not item.get("plan"):
            raise Setup(
                f"{sc.rfq}: no plan for {code} on the page: {deep_text(page)[:200]}"
            )
        plan = item["plan"]
        want = (
            (lp, target_of(lp) if target else None, walk_away_of(lp))
            if lp is not None
            else (None, None, None)
        )
        keys = ("ask", "target", "walk_away") if target else ("ask", "walk_away")
        got = tuple(D(plan[k]) if plan.get(k) is not None else None for k in keys)
        want = tuple(
            w
            for w, k in zip(want, ("ask", "target", "walk_away"), strict=True)
            if k in keys
        )
        if lp is not None and got != want:
            raise Setup(
                f"{sc.rfq} {code}: last paid / target / walk-away are {got}, the spec says {want} (a benchmark or older order?)"
            )
        if lp is not None and target and plan.get("target_basis") != "last_paid":
            raise Setup(
                f"{sc.rfq} {code}: the target's basis is {plan.get('target_basis')!r}, expected last_paid"
            )


def run_eval(prefix: str, body: Callable[..., None]) -> Any:
    """`g9.run_in_company` that turns a missing route or field into ONE finding and a set-up fault into ONE finding."""

    def inner(co: Apex, out: Any, check: Check, box: Any) -> None:
        try:
            body(co, out, check, box)
        except Missing as exc:
            out.find(
                "high",
                f"MISSING in this build, nothing judged after it (change {exc.const} in evals/negot.py): {exc}",
            )
        except Refused as exc:
            out.find("high", f"REFUSED by the platform, nothing judged after it: {exc}")
        except Setup as exc:
            out.find("medium", f"SET-UP could not be made, nothing judged: {exc}")

    return g9.run_in_company(prefix, inner)


# ---- the worked example of section 5 ----------------------------------------------------------------------------------
SHREE, PUNE, DECCAN = "SUP-003", "SUP-005", "SUP-001"
SPEC_ITEMS = [  # (Apex item standing in, quantity, last paid, name)
    ("RM-08", 200, "858.00", "Copper winding wire"),
    ("RM-09", 100, "415.00", "Bearing 6205"),
    ("RM-07", 500, "18.50", "Gasket set"),
]
COPPER, BEARING, GASKET = "RM-08", "RM-09", "RM-07"
FREIGHT = {SHREE: "3000.00", PUNE: "2000.00", DECCAN: "1500.00"}
# first quote, round 1, round 2 (price per item; None = not quoted)
FIRST = {
    SHREE: {COPPER: "927.00", BEARING: "450.00", GASKET: "21.00"},
    PUNE: {COPPER: "941.50", BEARING: "440.00", GASKET: "23.00"},
    DECCAN: {COPPER: None, BEARING: "445.00", GASKET: "19.50"},
}
ROUND1 = {
    SHREE: {COPPER: "900.00", BEARING: "445.00", GASKET: "20.00"},
    PUNE: {COPPER: "910.00", BEARING: "432.00", GASKET: "22.00"},
    DECCAN: {COPPER: None, BEARING: "436.00", GASKET: "19.20"},
}
ROUND2 = {
    SHREE: {COPPER: "875.00", BEARING: "445.00", GASKET: "20.00"},
    PUNE: {COPPER: "910.00", BEARING: "418.00", GASKET: "22.00"},
    DECCAN: {COPPER: None, BEARING: "420.00", GASKET: "17.50"},
}
# spec section 5, written out (the oracle's own figures are checked against these before anything is judged)
SPEC_TARGET = {COPPER: D("875.16"), BEARING: D("423.30"), GASKET: D("18.87")}
SPEC_WALK = {COPPER: D("900.90"), BEARING: D("435.75"), GASKET: D("19.43")}
SPEC_BEFORE_TOTAL, SPEC_AFTER_TOTAL, SPEC_CHEAPEST_TOTAL = (
    D("239300.00"),
    D("230250.00"),
    D("232050.00"),
)
SPEC_SHREE_ORDER, SPEC_DECCAN_ORDER = D("178000.00"), D("52250.00")
SPEC_SAVING_AT_TARGET, SPEC_SAVING_VS_BEFORE = D("6003.00"), D("9050.00")


def offers_of(sc: Scene, prices: dict[str, dict[str, str | None]]) -> dict[str, Offer]:
    return {
        sup: Offer(
            {sc.lines[c]: D(p) for c, p in per.items() if p is not None},
            D(FREIGHT[sup]),
        )
        for sup, per in prices.items()
    }


def spec_oracle_selfcheck(sc: Scene, check: Check) -> None:
    """The oracle must reproduce section 5 before it is used to judge anything."""
    qty, walk = sc.qty, {sc.lines[c]: w for c, w in SPEC_WALK.items()}
    for code, want in SPEC_TARGET.items():
        ln = sc.lines[code]
        check(
            target_of(sc.last_paid[ln]) == want
            and walk_away_of(sc.last_paid[ln]) == SPEC_WALK[code],
            f"the eval's own limits for {code} are wrong",
        )  # type: ignore[arg-type]
    before, _, _ = recommend(offers_of(sc, ROUND1), qty, walk)
    after, _, _ = recommend(offers_of(sc, ROUND2), qty, walk)
    cheap = cheapest_per_item(offers_of(sc, ROUND2), qty, walk)
    check(
        before is not None and before.total == SPEC_BEFORE_TOTAL,
        f"the eval's own plan before round 2 is {before and before.total}, the spec says {SPEC_BEFORE_TOTAL}",
    )
    check(
        after is not None
        and after.total == SPEC_AFTER_TOTAL
        and len(after.orders) == 2,
        f"the eval's own plan after round 2 is {after and after.total}, the spec says {SPEC_AFTER_TOTAL}",
    )
    check(
        cheap.total == SPEC_CHEAPEST_TOTAL,
        f"the eval's own cheapest per item is {cheap.total}, the spec says {SPEC_CHEAPEST_TOTAL}",
    )


def spec_scene(
    co: Apex,
    box: Any,
    stage: int,
    *,
    extra: list[tuple[str, dict[str, str | None], str]] | None = None,
) -> Scene:
    """The RFQ of section 5. stage 0: the first quotes are in; 1: round 1 sent and answered (the state 'before round 2');
    2: round 2 sent and answered. `extra` adds suppliers (code, first quote, freight) that quote and then answer
    every round with the same prices. The set-up is gated on the spec's limits."""
    items = [(c, q, lp) for c, q, lp, _ in SPEC_ITEMS]
    extras = extra or []
    sc = make_rfq(
        co,
        items,
        [DECCAN, PUNE, SHREE, *[e[0] for e in extras]],
        {c: n for c, _, _, n in SPEC_ITEMS},
        box,
    )
    for sup, prices in FIRST.items():
        enter_ok(co, sc, sup, prices, FREIGHT[sup])
    for sup, prices, freight in extras:
        enter_ok(co, sc, sup, prices, freight)
    gate_limits(sc)
    if stage >= 1:
        send_round(co, sc)
        _answer_round(co, sc, ROUND1, extras)
    if stage >= 2:
        send_round(co, sc)
        _answer_round(co, sc, ROUND2, extras)
    return sc


def _answer_round(
    co: Apex,
    sc: Scene,
    table: dict[str, dict[str, str | None]],
    extra: list[tuple[str, dict[str, str | None], str]],
) -> None:
    """Every supplier asked in the round answers from its link: with the table's prices, the extra suppliers keeping theirs."""
    for sup, prices in [*table.items(), *[(e[0], e[1]) for e in extra]]:
        if co.qd(
            "select 1 from rfq_counter_offer where rfq_no = :r and supplier_code = :s and response is null",
            r=sc.rfq,
            s=sup,
        ):
            supplier_reply(co, sc, sup, prices)


# ---- the message audit (section 3) ------------------------------------------------------------------------------------
def audit_message(
    body: str,
    *,
    own_prices: Iterable[Any],
    other_prices: Iterable[Any],
    asks: Iterable[Any],
    forbidden_figures: Iterable[Any],
    other_names: Iterable[str],
) -> list[str]:
    """What is wrong with one message to one supplier: an ask missing, a walk-away, another supplier's name or price."""
    bad: list[str] = []
    for ask in asks:
        if not figure(body, ask):
            bad.append(f"the ask {D(ask):.2f} is not in the message")
    for fig in forbidden_figures:
        if figure(body, fig):
            bad.append(
                f"it carries {D(fig):.2f}, which must not be there (walk-away, or the target before the final round)"
            )
    if re.search(r"walk[- ]?away", body, re.IGNORECASE):
        bad.append("it uses the words 'walk-away'")
    own = {D(p).quantize(CENT) for p in own_prices} | {
        D(p).quantize(CENT) for p in asks
    }
    for price in {D(p).quantize(CENT) for p in other_prices} - own:
        if figure(body, price):
            bad.append(f"it carries {price:.2f}, another supplier's price")
    for name in other_names:
        if name and re.search(re.escape(name), body, re.IGNORECASE):
            bad.append(f"it names another supplier: {name!r}")
    return bad


def supplier_names(co: Apex) -> dict[str, str]:
    return {r[0]: r[1] for r in co.q("select code, coalesce(trade_name, legal_name) from supplier")}


def mails_to(
    sc: Scene, supplier: str, mails: list[dict[str, Any]]
) -> list[dict[str, Any]]:
    to = sc.co.contact_email(supplier).lower()
    return [m for m in mails if to in str(m.get("to") or "").lower()]


def other_name_tokens(co: Apex, me: str, everyone: Iterable[str]) -> list[str]:
    """Names and codes by which another supplier could be recognised in a message to `me`."""
    names = supplier_names(co)
    out: list[str] = []
    for code in everyone:
        if code == me:
            continue
        full = names.get(code, "")
        out += [code, full, " ".join(full.split()[:2])]
    return [n for n in out if n]


def award_orders(co: Apex, rfq: str) -> list[dict[str, Any]]:
    return co.qd(
        "select no, supplier_code, status, taxable, total from po where rfq_no = :r order by no",
        r=rfq,
    )


def order_figure(co: Apex, po: dict[str, Any]) -> set[Decimal]:
    """What an order may call its value before GST: the taxable amount, with or without the charges (freight) beside it."""
    charges = D(
        co.one(
            "select coalesce(sum(amount), 0) from po_charge where po_no = :p",
            p=po["no"],
        )
    )
    return {D(po["taxable"]), D(po["taxable"]) + charges}
