"""Consolidation at sourcing (WP10, A11.2-A11.3): which approved lines may wait to be bought together, the hold on them,
and what each way of buying them costs.

After a request is approved and sourced, a line can wait a day or two so that lines of the same item, place and
supplier are bought on one order — but only when holding it cannot delay a need or quietly undo an automatic purchase.
This module finds those lines (`candidates`), says why each other line may not wait (`Exclusion`), keeps a proposal's
hold on them (`suggest`), and lets them go when the proposal is rejected or lapses (`reject`, `lapse_expired`).

Three rules shape it:

* a lane is one item, bought unit, delivery place, legal entity and supplier; only its lines whose need dates lie within
  `window_days` of the earliest are one group (the window model of `formulas/combining.within_window`, never
  `requests/combining.py`, which edits a request and must never run after approval);
* urgent, contract and single-source lines are never held, and neither is a line the touchless policy would have issued
  with no buyer, unless `consolidate_before_touchless` is on (`would_be_touchless`);
* a line waits under one hold at a time (`consolidation_line_one_hold`) and a lane has one live proposal
  (`consolidation_one_live`), both taken under `pg_advisory_xact_lock(hashtext('consolidation'))`.

The rule (window, grouping days, ordering and holding cost, minimum saving, expiry) is the versioned `consolidation_rule`
in force, scoped like `forward_buy_rule`: a category, item, or item-at-a-place row fills what it states and inherits the
rest. Its values and versions are copied onto the proposal, so a re-run can be read back against the rule it used.

A11.3 prices the options: `price_group` reads the supplier's price breaks, the freight lane, the item's shelf life and the
place's capacity, the rule in force and the order approval band each option lands in, and hands them to
`formulas/consolidation.evaluate`. The whole A/B/C/D/X table, the figures, the assumptions, the risks and the plain words
are written on the proposal, and the recommendation is recorded with those engine figures (`agents/recommendations`) —
a model never computes one (rule 2), and the words may later be reworded by the `sourcing` capability (the `ai` slot).
When the cheapest workable way is buying the lines as they are, or the saving is below the rule's minimum, nothing is
proposed: the group is written to the audit log with its figures and the lines are left free.

A11.4 confirms one feasible option and makes the order: the basis is worked out again under the same advisory lock, a
stale proposal is superseded and priced afresh, and a fresh one makes one order line per delivery date with every request
line, allocation and lane charge carried onto it. The confirming buyer becomes a maker and the order is directed, never
touchless. Nothing here makes a purchase order or writes a price until a person confirms.
"""

import json
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import date, datetime, time
from decimal import Decimal
from typing import Any

from sqlalchemy import text
from sqlalchemy.orm import Session

from p2p.agents import autonomy, recommendations
from p2p.approvals import budget, rules
from p2p.formulas import consolidation as fc
from p2p.formulas import touchless as tl
from p2p.formulas.calendar import IST, business_today
from p2p.formulas.combining import within_window
from p2p.formulas.money import format_inr, format_qty, round_money
from p2p.formulas.orders import current_gst_rate
from p2p.formulas.words import count
from p2p.masters import regions
from p2p.orders import service as ordering
from p2p.orders import workflow as order_workflow
from p2p.platform import audit, permissions, reference, settings, tenants, worker, workflows
from p2p.platform.sod import Actor
from p2p.sourcing import documents

SERVICE = Actor("service", "sourcing")
SWITCH = "consolidate_before_touchless"  # org_setting: off means a touchless lane is never held (R9)
DEFAULT_EXPIRY_WORKING_DAYS = 2
KIND = "consolidation"  # the recommendation kind the proposal's recommendation is recorded under
ZERO = Decimal("0.00")


class ConsolidationError(Exception):
    def __init__(self, message: str, status: int = 409) -> None:
        super().__init__(message)
        self.status = status


@dataclass(frozen=True)
class Rule:
    """The consolidation rule in force for a lane, with the rows it was composed from."""

    label: str  # "company v1 + C1 v2", the rows whose values were used
    version: int  # the company row's version, the integer the proposal stores
    rows: tuple[tuple[str, int], ...]  # (scope name, version) in the order they were laid over
    window_days: int
    group_days: int
    ordering_cost_per_po: Decimal
    holding_cost_pct_pa: Decimal
    min_saving_inr: Decimal
    manager_above_saving: Decimal | None
    expiry_working_days: int

    def as_settings(self) -> dict[str, Any]:
        """The values used, written onto the proposal so a re-run is reproducible (rule 8)."""
        return {
            "rule": self.label,
            "rule_version": self.version,
            "rows": [{"scope": name, "version": version} for name, version in self.rows],
            "window_days": self.window_days,
            "group_days": self.group_days,
            "ordering_cost_per_po": str(self.ordering_cost_per_po),
            "holding_cost_pct_pa": str(self.holding_cost_pct_pa),
            "min_saving_inr": str(self.min_saving_inr),
            "manager_above_saving": None if self.manager_above_saving is None else str(self.manager_above_saving),
            "expiry_working_days": self.expiry_working_days,
        }


@dataclass(frozen=True)
class Candidate:
    """One approved request line that may be held and bought with the others of its lane."""

    request_no: str
    line_no: int
    item_code: str
    name: str
    qty: Decimal
    uom: str | None
    base_qty: Decimal | None
    need_by: date
    est_price: Decimal | None
    price: Decimal  # what it would be bought at alone
    supplier_code: str
    location: str
    legal_entity: str | None
    category: str | None
    route: str
    contract_code: str | None
    quote_no: str | None
    price_record_id: int | None
    cost_centre_code: str | None
    gl_code: str | None

    @property
    def value(self) -> Decimal:
        return round_money(self.qty * self.price)


@dataclass(frozen=True)
class Exclusion:
    """A line that will not wait, and the words the To-source screen shows for it."""

    request_no: str
    line_no: int
    item_code: str | None
    name: str | None
    reason: str


@dataclass(frozen=True)
class Lane:
    """Lines that could be one order: the same item, bought unit, place, legal entity and supplier."""

    item_code: str
    uom: str | None
    location: str
    supplier_code: str
    legal_entity: str | None
    lines: tuple[Candidate, ...]


@dataclass(frozen=True)
class CandidateSet:
    lanes: list[Lane] = field(default_factory=list)
    excluded: list[Exclusion] = field(default_factory=list)


@dataclass
class SuggestResult:
    proposals: list[int] = field(default_factory=list)
    held: int = 0
    excluded: list[Exclusion] = field(default_factory=list)
    skipped: list[str] = field(default_factory=list)


# ---- the rule in force ------------------------------------------------------------------------


def _in_force(db: Session, on: date, *, category: str | None, item: str | None, location: str | None) -> Any:
    return (
        db.execute(
            text(
                "select * from consolidation_rule where category_code is not distinct from :c "
                "and item_code is not distinct from :i and location_code is not distinct from :l "
                "and effective_from <= :d and (effective_to is null or effective_to >= :d) "
                "order by version desc limit 1"
            ),
            {"c": category, "i": item, "l": location, "d": on},
        )
        .mappings()
        .first()
    )


FIELDS = (
    "window_days",
    "group_days",
    "ordering_cost_per_po",
    "holding_cost_pct_pa",
    "min_saving_inr",
    "manager_above_saving",
    "expiry_working_days",
)


def rule_for(db: Session, item: str, category: str | None, location: str | None, on: date) -> Rule:
    """The company row with each narrower row in force laid over it: category, item, item at the place."""
    scopes: list[tuple[str, str | None, str | None, str | None]] = [("company", None, None, None)]
    if category:
        scopes.append((category, category, None, None))
    scopes.append((item, None, item, None))
    if location:
        scopes.append((f"{item}@{location}", None, item, location))
    values: dict[str, Any] = {}
    rows: list[tuple[str, int]] = []
    version = 0
    for name, cat, code, place in scopes:
        found = _in_force(db, on, category=cat, item=code, location=place)
        if found is None:
            continue
        rows.append((name, int(found["version"])))
        values.update({f: found[f] for f in FIELDS if found[f] is not None})
        if name == "company":
            version = int(found["version"])
    if "window_days" not in values:
        raise ConsolidationError(f"no consolidation rule is in force on {on:%d %b %Y}")
    if not version:
        raise ConsolidationError(f"no company consolidation rule is in force on {on:%d %b %Y}")
    manager = values.get("manager_above_saving")
    return Rule(
        " + ".join(f"{name} v{ver}" for name, ver in rows),
        version,
        tuple(rows),
        int(values["window_days"]),
        int(values["group_days"]),
        Decimal(values["ordering_cost_per_po"]),
        Decimal(values["holding_cost_pct_pa"]),
        Decimal(values["min_saving_inr"]),
        None if manager is None else Decimal(manager),
        int(values["expiry_working_days"]),
    )


def hold_touchless(db: Session) -> bool:
    """Whether a lane the touchless policy would issue with no buyer may still be held (default off, R9)."""
    return settings.value(db, SWITCH, "off") == "on"


# ---- money and lanes -------------------------------------------------------------------------


def freight_for(db: Session, supplier: str, location: str | None, on: date) -> Decimal | None:
    """One delivery on the lane in force on the date: the supplier at the place, else its region, else the open lane.

    None means the freight is unknown (no row, or a row that says so): the option is then priced at zero and marked
    "freight unknown", never silently treated as free.
    """
    rows = db.execute(
        text(
            "select f.per_delivery from freight_rate f where f.supplier_code = :s "
            "and f.valid_from <= :d and (f.valid_to is null or f.valid_to >= :d) "
            "and (f.location_code = :l "
            "or f.region_code = (select l.region_code from location l where l.code = :l) "
            "or (f.location_code is null and f.region_code is null)) "
            "order by (f.location_code is not null) desc, (f.region_code is not null) desc, f.valid_from desc, f.id desc "
            "limit 1"
        ),
        {"s": supplier, "l": location, "d": on},
    ).first()
    return None if rows is None or rows[0] is None else Decimal(rows[0])


def _buyer_tier_top(db: Session, on: date) -> Decimal | None:
    """The top of the band with no approver, or None when every order needs one (as orders/touchless.py reads it)."""
    try:
        lowest = rules.find_rule(db, "po", Decimal(0), on)
    except rules.ApprovalRuleError:
        return None
    return lowest.max_value if lowest.is_automatic else None


def _advance_pct(db: Session, supplier: str) -> int:
    row = db.execute(
        text(
            "select coalesce(t.advance_pct, 0) from supplier s left join payment_terms t "
            "on t.code = s.payment_terms_code where s.code = :c"
        ),
        {"c": supplier},
    ).first()
    return int(row[0]) if row else 0


def _budget_over(db: Session, line: Candidate, as_of: date) -> str | None:
    """The budget check's words when the line's account is over; a line with no GL account is not checked.

    The request's own figures are used, the ones its approval saw. A request whose account is over is not going to be
    issued touchless as a whole, so treating that as the line's own state is the safe direction for this test.
    """
    if not line.gl_code:
        return None
    over = [c for c in budget.check_request(db, line.request_no, as_of, final_prices=True) if c.check.status == "over"]
    return budget.summary(over) if over else None


def would_be_touchless(db: Session, line: Candidate, as_of: date) -> tuple[bool, str]:
    """Would this line, bought alone, be issued and sent with no buyer? Conservative: any doubt means yes (do not hold).

    Built from `formulas/touchless.checks` with the facts the line itself carries: its route and price, the supplier and
    its documents, the approval band at its value plus the lane's freight, the automation gate (`po.issue`) and the
    budget. No order exists yet, so the checks that need one (a revision, a directed line) are answered as they will be:
    no revision, not directed.
    """
    from p2p.orders import touchless as order_touchless  # noqa: PLC0415 - orders read the same rule

    if line.route not in tl.TOUCHLESS_ROUTES:
        return False, f"a {line.route.replace('_', ' ')} line always waits for a buyer"
    try:
        t_rule = order_touchless.rule_for(db, as_of)
    except order_touchless.TouchlessRuleError as exc:
        return False, str(exc)
    freight = freight_for(db, line.supplier_code, line.location, as_of) or Decimal(0)
    total = line.value + freight
    try:
        band = rules.find_rule(db, "po", total, as_of)
    except rules.ApprovalRuleError as exc:
        return False, str(exc)
    status = db.execute(text("select status from supplier where code = :c"), {"c": line.supplier_code}).scalar()
    gate = autonomy.gate(db, "po.issue", value=total, confidence=1.0)
    facts = tl.Facts(
        total=total,
        buyer_tier=band.is_automatic,
        buyer_tier_max=band.max_value if band.is_automatic else _buyer_tier_top(db, as_of),
        supplier=line.supplier_code,
        supplier_status=str(status or "unknown"),
        lines=(tl.OrderLine(line.name, line.route, line.price, line.est_price),),
        contracts=(),
        budget_over=_budget_over(db, line, as_of),
        gate_allowed=gate.allowed,
        gate_reason=gate.reason,
        advance_pct=_advance_pct(db, line.supplier_code),
    )
    found = tl.checks(facts, t_rule)
    return all(c.passed for c in found), tl.reason(found)


def lane_key(line: Candidate) -> tuple[str, str | None, str, str | None, str]:
    return (line.item_code, line.uom, line.location, line.legal_entity, line.supplier_code)


# ---- the candidates ---------------------------------------------------------------------------

_CANDIDATES = """
    select rl.request_no, rl.line_no, rl.item_code, coalesce(i.name, rl.free_text) as name,
           rl.qty, rl.uom, rl.base_qty, coalesce(rl.need_by, r.need_by) as need_by,
           coalesce(rl.est_price, i.standard_price) as est_price,
           rl.cost_centre_code, rl.gl_code,
           coalesce(nullif(rl.category_code, ''), i.category_code) as category,
           coalesce(rl.delivery_location, r.ship_to_location) as location,
           r.priority,
           d.route, d.method, d.supplier_code as decision_supplier, d.contract_code,
           d.price as decision_price, d.price_record_id, d.rfq_no,
           a.supplier_code as award_supplier, a.price as award_price, a.quote_no as award_quote,
           (select count(*) from award a2
              join rfq_line l2 on l2.rfq_no = a2.rfq_no and l2.line_no = a2.rfq_line_no
             where l2.request_no = rl.request_no and l2.request_line_no = rl.line_no
               and a2.status = 'final' and a2.lapsed_at is null) as award_count,
           exists (select 1 from po_line_source s where s.request_no = rl.request_no
                   and s.request_line_no = rl.line_no and s.status <> 'cancelled') as ordered,
           exists (select 1 from consolidation_line c where c.request_no = rl.request_no
                   and c.request_line_no = rl.line_no and c.state = 'held') as held
    from request_line rl
    join request r on r.no = rl.request_no
    join sourcing_decision d on d.request_no = rl.request_no and d.line_no = rl.line_no
    left join item i on i.code = rl.item_code
    left join lateral (
        select a.supplier_code, a.price, a.quote_no
        from award a join rfq_line l on l.rfq_no = a.rfq_no and l.line_no = a.rfq_line_no
        where l.request_no = rl.request_no and l.request_line_no = rl.line_no
          and a.status = 'final' and a.lapsed_at is null
        order by a.qty desc nulls last, a.supplier_code
        limit 1
    ) a on true
    where r.status = 'approved' and rl.status = 'sourcing' and rl.item_code is not null
      and (cast(:loc as text) is null or coalesce(rl.delivery_location, r.ship_to_location) = cast(:loc as text))
      and (cast(:proposal as bigint) is null or exists (select 1 from consolidation_line c
           where c.proposal_id = cast(:proposal as bigint) and c.request_no = rl.request_no
             and c.request_line_no = rl.line_no and c.state = 'held'))
"""


def _legal_entity(db: Session) -> str | None:
    """The legal entity a line is bought for. One per company until WP1, so the key is trivially equal today."""
    return None


def _excluded(row: Any, reason: str) -> Exclusion:
    return Exclusion(str(row["request_no"]), int(row["line_no"]), row["item_code"], row["name"], reason)


def _candidate(db: Session, row: Any, as_of: date, switch_on: bool) -> tuple[Candidate | None, Exclusion | None]:
    """The line as a candidate, or the reason it will not wait. The order of the reasons follows the design (2.2)."""
    route = str(row["route"] or "")
    if row["priority"] in ("urgent", "emergency"):
        return None, _excluded(row, "urgent: never held for a saving")
    if route == "contract":
        code = row["contract_code"]
        return None, _excluded(
            row, f"on contract {code}: the price is fixed" if code else "on a contract: the price is fixed"
        )
    if route == "single_source":
        return None, _excluded(row, "single source: nobody else may be asked")
    if route == "emergency":
        return None, _excluded(row, "emergency: never held for a saving")
    if row["need_by"] is None:
        return None, _excluded(row, "no need date: nothing to plan, so nothing to hold it for")
    supplier, price, quote_no = row["decision_supplier"], row["decision_price"], None
    if route == "rfq":
        if int(row["award_count"] or 0) > 1:
            return None, _excluded(row, "split between suppliers: each part is ordered on its own")
        supplier, price, quote_no = row["award_supplier"], row["award_price"], row["award_quote"]
    if supplier is None:
        return None, _excluded(row, "no supplier chosen yet: consolidated at the quotation stage")
    if price is None:
        return None, _excluded(row, "no price on file: a buyer must source it first")
    docs = documents.check_supplier(db, str(supplier), as_of)
    if not docs.ok:
        return None, _excluded(row, f"supplier {supplier} cannot be used: " + "; ".join(docs.blocking))
    status = db.execute(text("select status from supplier where code = :c"), {"c": supplier}).scalar()
    if status != "active":
        return None, _excluded(row, f"supplier {supplier} is {status or 'unknown'}: it cannot be ordered yet")
    line = Candidate(
        request_no=str(row["request_no"]),
        line_no=int(row["line_no"]),
        item_code=str(row["item_code"]),
        name=str(row["name"] or row["item_code"]),
        qty=Decimal(row["qty"]),
        uom=row["uom"],
        base_qty=None if row["base_qty"] is None else Decimal(row["base_qty"]),
        need_by=row["need_by"],
        est_price=None if row["est_price"] is None else Decimal(row["est_price"]),
        price=Decimal(price),
        supplier_code=str(supplier),
        location=str(row["location"]),
        legal_entity=_legal_entity(db),
        category=row["category"],
        route=route,
        contract_code=row["contract_code"],
        quote_no=quote_no,
        price_record_id=row["price_record_id"],
        cost_centre_code=row["cost_centre_code"],
        gl_code=row["gl_code"],
    )
    if not switch_on:
        touchless, why = would_be_touchless(db, line, as_of)
        if touchless:
            return None, _excluded(row, "issued without a buyer under the touchless policy")
    return line, None


def candidates(db: Session, as_of: date, location: str | None = None) -> CandidateSet:
    """Every approved, sourced line that may wait to be bought together, grouped by lane, and why each other will not.

    A line already ordered or already held is not waiting: it is left out without a reason, since its own record says
    where it is. The rest are either a candidate or an `Exclusion` with the words the To-source screen shows.
    """
    switch_on = hold_touchless(db)
    lanes: dict[tuple[str, str | None, str, str | None, str], list[Candidate]] = {}
    out = CandidateSet()
    for row in db.execute(text(_CANDIDATES), {"loc": location, "proposal": None}).mappings():
        if row["ordered"] or row["held"]:
            continue
        line, why = _candidate(db, row, as_of, switch_on)
        if why is not None:
            out.excluded.append(why)
        elif line is not None:
            lanes.setdefault(lane_key(line), []).append(line)
    for key in sorted(lanes, key=lambda k: tuple(str(x or "") for x in k)):
        lines = sorted(lanes[key], key=lambda c: (c.need_by, c.request_no, c.line_no))
        first = lines[0]
        out.lanes.append(
            Lane(first.item_code, first.uom, first.location, first.supplier_code, first.legal_entity, tuple(lines))
        )
    return out


# ---- proposing and holding --------------------------------------------------------------------


def _clusters(lines: tuple[Candidate, ...], window_days: int) -> list[list[Candidate]]:
    """The lane split into groups whose need dates lie within the window of the group's earliest (the design's rule)."""
    groups: list[list[Candidate]] = []
    for line in sorted(lines, key=lambda c: (c.need_by, c.request_no, c.line_no)):
        if groups and within_window([groups[-1][0].need_by, line.need_by], window_days):
            groups[-1].append(line)
        else:
            groups.append([line])
    return groups


def _live(db: Session) -> set[tuple[str, str, str]]:
    return {
        (str(r[0]), str(r[1]), str(r[2]))
        for r in db.execute(
            text("select item_code, location_code, supplier_code from consolidation_proposal where status = 'proposed'")
        )
    }


# ---- the price basis and the option table (A11.3) ----------------------------------------------


@dataclass(frozen=True)
class Facts:
    """The item and place facts the comparison needs, read once for the lane."""

    lead_days: int
    gst_rate: Decimal | None
    moq: Decimal | None
    pack_size: Decimal | None
    shelf_life_days: int | None
    storage_capacity: Decimal | None


@dataclass(frozen=True)
class Band:
    """The order approval band a total falls in, as the proposal cites it (rule 8)."""

    rule: str
    version: int
    roles: tuple[str, ...]
    min_value: Decimal

    @property
    def rank(self) -> tuple[Decimal, int, str, int]:
        """Its place in the ladder: a higher band starts at a larger value (roles, code and version break a tie)."""
        return self.min_value, len(self.roles), self.rule, self.version

    def as_json(self) -> dict[str, Any]:
        return {
            "rule": self.rule,
            "version": self.version,
            "roles": list(self.roles),
            "approver_role": self.roles[0] if self.roles else "automatic",
        }


@dataclass(frozen=True)
class Pricing:
    """The A/B/C/D/X table a proposal stores with its figures, assumptions, risks and words — or why it is not proposed."""

    options: dict[str, Any]
    figures: dict[str, Any]
    assumptions: list[str]
    risks: list[str]
    recommended: str | None
    saving: Decimal | None
    explanation: str
    evidence: list[dict[str, Any]]
    rule_versions: dict[str, str]
    suppress_reason: str | None = None


def _positive(value: Any) -> Decimal | None:
    """A quantity fact that only counts when it is above zero (an MOQ or pack of zero is no limit)."""
    return None if value is None or Decimal(value) <= 0 else Decimal(value)


def _facts(db: Session, lane: Lane, first: Candidate, as_of: date) -> Facts:
    """The lead time, GST rate, minimum order, pack, shelf life and storage capacity of the item at the place."""
    row = (
        db.execute(
            text(
                "select i.moq, i.pack_size, i.shelf_life_days, i.gst_rate_before, i.gst_rate_after, "
                "i.gst_rate_change_date, il.storage_capacity, "
                "coalesce(il.lead_days_override, (select pr.lead_days from price_record pr where pr.id = :rid), "
                "i.default_lead_days, 0) as lead_days "
                "from item i left join item_location il on il.item_code = i.code and il.location_code = :loc "
                "where i.code = :item"
            ),
            {"rid": first.price_record_id, "loc": lane.location, "item": lane.item_code},
        )
        .mappings()
        .first()
    )
    if row is None:  # an item that is not on record: nothing to limit or tax it by
        return Facts(0, None, None, None, None, None)
    return Facts(
        lead_days=int(row["lead_days"] or 0),
        gst_rate=current_gst_rate(row["gst_rate_before"], row["gst_rate_after"], row["gst_rate_change_date"], as_of),
        moq=_positive(row["moq"]),
        pack_size=_positive(row["pack_size"]),
        shelf_life_days=None if row["shelf_life_days"] is None else int(row["shelf_life_days"]),
        storage_capacity=None if row["storage_capacity"] is None else Decimal(row["storage_capacity"]),
    )


def _ladder(
    db: Session, lane: Lane, group: Sequence[Candidate], as_of: date
) -> tuple[tuple[tuple[Decimal, Decimal], ...], bool]:
    """The supplier's price breaks for the item at the place, and whether the price already carries the freight.

    A break applies to the whole order quantity (design 3.3). When a line's own price is not on the ladder (a quote, a
    last price paid), the ladder is not used: the price it would really be bought at is the only break, so the comparison
    never invents a price the buyer has not got.
    """
    first = group[0]
    rows = (
        []
        if first.quote_no
        else db.execute(
            text(
                "select pr.id, pr.price, coalesce(pr.min_qty, 0) as min_qty, pr.freight_included "  # noqa: S608
                "from price_record pr "
                "where pr.supplier_code = :s and pr.item_code = :i and pr.uom is not distinct from :u "
                "and pr.status = 'active' and pr.valid_from <= :d and (pr.valid_to is null or pr.valid_to >= :d) "
                f"and {regions.price_in_scope('pr')} order by coalesce(pr.min_qty, 0), pr.id"
            ),
            {"s": lane.supplier_code, "i": lane.item_code, "u": lane.uom, "d": as_of, "loc": lane.location},
        )
        .mappings()
        .all()
    )
    if rows:
        ladder = tuple((Decimal(r["min_qty"]), Decimal(r["price"])) for r in rows)
        if all(fc.price_at(ladder, line.qty) == line.price for line in group):
            chosen = next((r for r in rows if r["id"] == first.price_record_id), rows[0])
            return ladder, bool(chosen["freight_included"])
    return ((Decimal(0), max(line.price for line in group)),), False


def price_basis(db: Session, lane: Lane, group: Sequence[Candidate], facts: Facts, as_of: date) -> fc.PriceBasis:
    """The breaks, the freight lane (None = unknown), and the earliest day the goods can arrive on the place's calendar."""
    breaks, included = _ladder(db, lane, group, as_of)
    freight = None if included else freight_for(db, lane.supplier_code, lane.location, as_of)
    calendar = reference.calendar_for_location(db, lane.location)
    return fc.PriceBasis(
        breaks=breaks,
        freight_per_delivery=freight,
        freight_included=included,
        lead_days=facts.lead_days,
        earliest_delivery=calendar.add_working_days(as_of, facts.lead_days),
    )


def _budget_blocked(db: Session, group: Sequence[Candidate]) -> frozenset[date]:
    """A day of each month a line's account has no room in, under a block policy (the engine reads the month).

    The request is checked at its own figures, the ones its approval saw: a request whose account is over would not be
    ordered as a whole either.
    """
    months = sorted({(line.need_by.year, line.need_by.month) for line in group})
    blocked: set[date] = set()
    for line in group:
        if not line.gl_code:
            continue
        for year, month in months:
            day = date(year, month, 15)
            if budget.blocked(budget.check_request(db, line.request_no, day, final_prices=False)):
                blocked.add(day)
    return frozenset(blocked)


def costs_for(db: Session, group: Sequence[Candidate], rule: Rule, facts: Facts) -> fc.Costs:
    """The figures that decide the comparison, from the rule in force and the item and place facts."""
    return fc.Costs(
        ordering_cost_per_po=rule.ordering_cost_per_po,
        holding_pct_pa=rule.holding_cost_pct_pa,
        group_days=rule.group_days,
        storage_capacity=facts.storage_capacity,
        budget_blocked_dates=_budget_blocked(db, group),
        moq=facts.moq,
        pack_size=facts.pack_size,
        location=group[0].location,
    )


def _band(db: Session, total: Decimal, as_of: date) -> Band | None:
    try:
        found = rules.find_rule(db, "po", total, as_of)
    except rules.ApprovalRuleError:
        return None  # no rule fits: the option cannot be approved at this value, and the reason is recorded below
    return Band(found.code, found.version, found.roles, found.min_value)


def _orders(option: fc.Option, basis: fc.PriceBasis, rate: Decimal | None) -> list[tuple[Decimal, Decimal, Decimal]]:
    """Each order the option makes, as (taxable value, GST, total). A makes one per delivery; the others make one.

    The approval band is read on these: an option of three orders is approved as three, each on its own value, so the
    band compared against a single line is the highest of them (design 6.1). Ordering and holding never reach an order.
    """
    each_freight = (
        ZERO
        if basis.freight_included or basis.freight_per_delivery is None
        else round_money(basis.freight_per_delivery)
    )
    groups: list[tuple[Sequence[fc.Delivery], Decimal, Decimal]]
    if option.code == "A":
        groups = [
            ((delivery,), each_freight, fc.price_at(basis.breaks, delivery.qty)) for delivery in option.deliveries
        ]
    else:
        groups = [(option.deliveries, option.freight, fc.price_at(basis.breaks, option.order_qty))]
    out: list[tuple[Decimal, Decimal, Decimal]] = []
    for deliveries, freight, price in groups:
        goods = [round_money(line.qty * price) for delivery in deliveries for line in delivery.lines]
        taxable = sum(goods, ZERO) + freight
        tax = (
            sum((round_money(value * rate / 100) for value in goods), ZERO) + round_money(freight * rate / 100)
            if rate is not None
            else ZERO
        )
        out.append((taxable, tax, taxable + tax))
    return out


def _option_json(
    option: fc.Option, taxable: Decimal, gst: Decimal, order_total: Decimal, band: Band | None
) -> dict[str, Any]:
    """One row of the stored option table: every figure, its deliveries, its reasons and its band."""
    return {
        "deliveries": [
            {
                "date": str(delivery.date),
                "qty": format_qty(delivery.qty),
                "lines": [
                    {"request_no": line.request_no, "line_no": line.line_no, "qty": format_qty(line.qty),
                     "need_by": str(line.need_by)}
                    for line in delivery.lines
                ],
            }
            for delivery in option.deliveries
        ],
        "pos": option.pos,
        "order_qty": format_qty(option.order_qty),
        "goods": str(option.goods),
        "freight": str(option.freight),
        "ordering": str(option.ordering),
        "holding": str(option.holding),
        "total": str(option.total),
        "taxable": str(taxable),
        "gst": str(gst),
        "order_total": str(order_total),
        "saving": None if option.saving is None else str(option.saving),
        "freight_unknown": option.freight_unknown,
        "feasible": option.feasible,
        "reasons": list(option.reasons),
        "band": None if band is None else band.as_json(),
    }  # fmt: skip


def price_group(db: Session, lane: Lane, group: Sequence[Candidate], rule: Rule, as_of: date) -> Pricing:
    """Price the whole A/B/C/D/X table for the group and say whether it is worth proposing. Writes nothing.

    Every figure comes from `formulas/consolidation.evaluate`; this function reads the price ladder, the freight lane, the
    item and place facts and each option's approval band, and applies the one rule the engine does not know: a merged
    order may never be approved below the band of any single line it carries (R8).
    """
    first = group[0]
    facts = _facts(db, lane, first, as_of)
    basis = price_basis(db, lane, group, facts, as_of)
    costs = costs_for(db, group, rule, facts)
    candidates = [
        fc.Candidate(line.request_no, line.line_no, line.qty, line.need_by, line.price, facts.shelf_life_days,
                     line.cost_centre_code, line.gl_code)
        for line in group
    ]  # fmt: skip
    evaluation = fc.evaluate(candidates, basis, costs)

    options: dict[str, Any] = {}
    bands: dict[str, Band | None] = {}
    for code in fc.CODES:
        option = evaluation.options[code]
        orders = _orders(option, basis, facts.gst_rate)
        taxable = sum((order[0] for order in orders), ZERO)
        gst = sum((order[1] for order in orders), ZERO)
        order_total = sum((order[2] for order in orders), ZERO)
        found = [_band(db, order[0], as_of) for order in orders]  # each order's value before GST (owner, 11 Dec)
        found_bands = [band for band in found if band is not None]
        bands[code] = max(found_bands, key=lambda band: band.rank) if len(found_bands) == len(found) else None
        options[code] = _option_json(option, taxable, gst, order_total, bands[code])
        if bands[code] is None:
            options[code]["feasible"] = False
            options[code]["reasons"].append(
                f"no order approval rule fits {format_inr(taxable)} before GST on {_day(as_of)}"
            )

    baseline = bands["A"]
    for code in ("B", "C", "D", "X"):
        band = bands[code]
        if baseline is None or band is None or band.rank >= baseline.rank:
            continue
        why = (
            f"an order of {format_inr(Decimal(options[code]['taxable']))} before GST falls in band {band.rule}, below a single "
            f"line's {baseline.rule}: it may not be approved at a lower band"
        )
        options[code]["feasible"] = False
        options[code]["reasons"].append(why)

    feasible = [evaluation.options[code] for code in fc.CODES if options[code]["feasible"]]
    recommended = min(feasible, key=fc.rank).code if feasible else None
    total_a = evaluation.options["A"].total
    saving = None if recommended in (None, "A") else total_a - evaluation.options[recommended].total

    return Pricing(
        options=options,
        figures=_figures(lane, group, rule, evaluation, options, recommended, saving, facts),
        assumptions=_assumptions(rule, basis, facts),
        risks=_risks(lane, group, evaluation, recommended, basis),
        recommended=recommended,
        saving=saving,
        explanation=_explanation(lane, group, options, rule, recommended, saving),
        evidence=_evidence(group, first),
        rule_versions=_rule_versions(rule, bands, recommended),
        suppress_reason=_suppress(rule, options, recommended, saving),
    )


def _figures(
    lane: Lane,
    group: Sequence[Candidate],
    rule: Rule,
    evaluation: fc.Evaluation,
    options: dict[str, Any],
    recommended: str | None,
    saving: Decimal | None,
    facts: Facts,
) -> dict[str, Any]:
    """The recommended option's figures and the lines' own, in one record the words and the recommendation are built from."""
    chosen = options[recommended] if recommended is not None else options["A"]
    return {
        "item": lane.item_code,
        "item_name": group[0].name,
        "uom": lane.uom,
        "location": lane.location,
        "supplier": lane.supplier_code,
        "quantity": format_qty(sum((line.qty for line in group), ZERO)),
        "lines": [
            {"request_no": line.request_no, "line_no": line.line_no, "qty": format_qty(line.qty),
             "need_by": str(line.need_by), "unit_price": str(line.price),
             "est_price": None if line.est_price is None else str(line.est_price)}
            for line in group
        ],
        "recommended": recommended,
        "saving": None if saving is None else str(saving),
        "total_separate": str(evaluation.options["A"].total),
        "total": chosen["total"],
        "goods": chosen["goods"],
        "freight": chosen["freight"],
        "ordering": chosen["ordering"],
        "holding": chosen["holding"],
        "taxable": chosen["taxable"],
        "gst": chosen["gst"],
        "order_total": chosen["order_total"],
        "pos": chosen["pos"],
        "deliveries": [delivery["date"] for delivery in chosen["deliveries"]],
        "freight_unknown": chosen["freight_unknown"],
        "band": chosen["band"],
        "rule": rule.label,
        "rule_version": rule.version,
        "window_days": rule.window_days,
        "group_days": rule.group_days,
        "ordering_cost_per_po": str(rule.ordering_cost_per_po),
        "holding_cost_pct_pa": str(rule.holding_cost_pct_pa),
        "min_saving_inr": str(rule.min_saving_inr),
        "gst_rate": None if facts.gst_rate is None else str(facts.gst_rate),
    }  # fmt: skip


def _assumptions(rule: Rule, basis: fc.PriceBasis, facts: Facts) -> list[str]:
    """What the comparison assumes, said on the proposal rather than left silent (design §1)."""
    out = [
        "a price break applies to the whole quantity on the order, not to each unit in turn",
        f"holding cost is a proxy: {rule.holding_cost_pct_pa}% a year on calendar days early, at the order price",
        f"ordering cost is {format_inr(rule.ordering_cost_per_po)} per order, never per line",
        "one legal entity in this company, so every line is bought for the same one",
        "the comparison total is not the order total: the order carries goods, freight and GST, never ordering or holding",
    ]
    if basis.freight_included:
        out.append("the price already carries the freight, so nothing is added for it")
    elif basis.freight_per_delivery is None:
        out.append("the freight for this lane is unknown, so every option is compared with freight at nothing")
    else:
        out.append(f"freight is {format_inr(basis.freight_per_delivery)} per delivery, from the lane rate")
    if facts.gst_rate is None:
        out.append("the item has no GST rate, so the order total shown is before tax")
    if facts.shelf_life_days is not None:
        out.append(f"the item keeps {count(facts.shelf_life_days, 'day')}")
    if facts.storage_capacity is not None:
        out.append(f"the store takes {format_qty(facts.storage_capacity)} of this item")
    return out


def _risks(
    lane: Lane, group: Sequence[Candidate], evaluation: fc.Evaluation, recommended: str | None, basis: fc.PriceBasis
) -> list[str]:
    """What could go wrong with the recommended option, in words; never costed (design 3.7)."""
    out: list[str] = []
    if len(group) > 1:
        qty = sum((line.qty for line in group), ZERO)
        out.append(f"one lot of {format_qty(qty)}: if it fails inspection, all {count(len(group), 'line')} are short")
        out.append(f"{count(len(group), 'requirement')} would then depend on {lane.supplier_code}")
    if recommended is not None:
        option = evaluation.options[recommended]
        early = [
            (line, (line.need_by - delivery.date).days)
            for delivery in option.deliveries
            for line in delivery.lines
            if line.need_by > delivery.date
        ]
        if early:
            parts = [f"{format_qty(line.qty)} for {count(days, 'day')}" for line, days in early]
            out.append(f"stock waits at {lane.location}: {' and '.join(parts)} before it is needed")
    if basis.freight_per_delivery is None and not basis.freight_included:
        out.append("freight is unknown for this lane: the comparison may change once a rate is on file")
    return out


def _day(value: Any) -> str:
    day = value if isinstance(value, date) else date.fromisoformat(str(value))
    return f"{day.day} {day:%b}"


def _schedule(group: Sequence[Candidate]) -> str:
    """'60 on 5 Dec, 50 on 10 Dec and 100 on 15 Dec'."""
    ordered = sorted(group, key=lambda line: (line.need_by, line.request_no, line.line_no))
    parts = [f"{format_qty(line.qty)} on {_day(line.need_by)}" for line in ordered]
    return f"{', '.join(parts[:-1])} and {parts[-1]}" if len(parts) > 1 else parts[0]


def _explanation(
    lane: Lane,
    group: Sequence[Candidate],
    options: dict[str, Any],
    rule: Rule,
    recommended: str | None,
    saving: Decimal | None,
) -> str:
    """The template words: the engine's figures, written plainly. A model may only reword this (the `ai` slot, A12)."""
    chosen = options[recommended] if recommended is not None else options["A"]
    apart = format_inr(Decimal(options["A"]["total"]))
    words = [
        f"{count(len(group), 'approved line')} of {group[0].name} at {lane.location} from {lane.supplier_code}: "
        f"{_schedule(group)}."
    ]
    if recommended in (None, "A"):
        words.append(
            f"Option A, under consolidation rule {rule.label}: bought as they are they cost {apart}; no option that "
            f"merges them is cheaper or workable."
        )
    else:
        dates = [delivery["date"] for delivery in chosen["deliveries"]]
        delivered = (
            f"everything on {_day(dates[0])}"
            if len(dates) == 1
            else "deliveries on " + " and ".join(_day(day) for day in dates)
        )
        words.append(
            f"Option {recommended}, under consolidation rule {rule.label}: one order with {delivered} costs "
            f"{format_inr(Decimal(chosen['total']))} against {apart} bought separately, a saving of "
            f"{format_inr(Decimal(str(saving)))}."
        )
    band = chosen["band"]
    words.append(
        f"The order itself (goods, freight and GST) is {format_inr(Decimal(chosen['order_total']))}"
        + (f", approved by rule {band['rule']} ({band['approver_role']})." if band else ".")
    )
    if chosen["freight_unknown"]:
        words.append("Freight is unknown on this lane and counted as nothing.")
    late = options["X"]["reasons"]
    if late:
        words.append(f"X (all on {_day(options['X']['deliveries'][0]['date'])}) cannot: {late[0]}.")
    return " ".join(words)


def _evidence(group: Sequence[Candidate], first: Candidate) -> list[dict[str, Any]]:
    """What the recommendation was made on: every request line, and the price or quote it was bought at."""
    out: list[dict[str, Any]] = [{"kind": "request", "id": f"{line.request_no}/{line.line_no}"} for line in group]
    if first.price_record_id is not None:
        out.append({"kind": "price_record", "id": first.price_record_id})
    if first.quote_no:
        out.append({"kind": "quote", "id": first.quote_no})
    return out


def _rule_versions(rule: Rule, bands: dict[str, Band | None], recommended: str | None) -> dict[str, str]:
    out = {"consolidation_rule": rule.label}
    band = bands.get(recommended) if recommended is not None else None
    if band is not None:
        out["approval_rule"] = f"po {band.rule} v{band.version}"
    return out


def _why_apart(options: dict[str, Any]) -> str:
    """Why buying the lines as they are is the answer, the merged options' own reasons first."""
    reasons = [why for code in ("B", "C", "D") for why in options[code]["reasons"]]
    if reasons:
        return "bought as they are: " + "; ".join(dict.fromkeys(reasons))[:400]
    return "bought as they are: merging them is no cheaper"


def _suppress(rule: Rule, options: dict[str, Any], recommended: str | None, saving: Decimal | None) -> str | None:
    """Why no proposal is written (design 2.4): nothing works, buying them apart is best, or the saving is too small."""
    if recommended is None:
        first = options["A"]["reasons"]
        return f"no option can be bought as it stands: {first[0]}" if first else "no option can be bought as it stands"
    if recommended == "A":
        return _why_apart(options)
    if saving is None or saving < rule.min_saving_inr:
        return (
            f"the saving of {format_inr(saving if saving is not None else ZERO)} is below the rule's minimum of "
            f"{format_inr(rule.min_saving_inr)}"
        )
    return None


def _key(lane: Lane) -> str:
    return f"{lane.item_code}@{lane.location}:{lane.supplier_code}"


def _keep_apart(db: Session, lane: Lane, group: Sequence[Candidate], rule: Rule, priced: Pricing, actor: Actor) -> None:
    """Record why a group is not proposed: its lines are ordered as they are and nothing is held (design 2.4)."""
    audit.record(
        db,
        actor,
        "sourcing.consolidation_kept_apart",
        "consolidation_proposal",
        _key(lane),
        after={
            "item": lane.item_code,
            "location": lane.location,
            "supplier": lane.supplier_code,
            "lines": [f"{line.request_no}/{line.line_no}" for line in group],
            "options": {code: row["total"] for code, row in priced.options.items()},
            "recommended": priced.recommended,
            "saving": None if priced.saving is None else str(priced.saving),
        },
        reason=priced.suppress_reason,
        rule_version=rule.label,
    )


def _price_basis(db: Session, line: Candidate, as_of: date) -> str:
    """Where the price the group would be bought at comes from, as the proposal records it."""
    if line.quote_no:
        return "quote"
    if line.contract_code:
        return "contract"
    on_file = db.execute(
        text(
            "select 1 from price_record where supplier_code = :s and item_code = :i "
            "and uom is not distinct from :u and status = 'active' and valid_from <= :d "
            "and (valid_to is null or valid_to >= :d) limit 1"
        ),
        {"s": line.supplier_code, "i": line.item_code, "u": line.uom, "d": as_of},
    ).first()
    return "price_list" if on_file else "last_paid"


def _propose(
    db: Session, lane: Lane, group: list[Candidate], rule: Rule, as_of: date, actor: Actor, priced: Pricing
) -> int:
    """One proposal for the group, with the rule it used and everything priced, and a hold on each of its lines.

    The recommendation is recorded first, from the engine's own figures, and the proposal points at it; the caller
    commits. A model has no part in any figure here (rule 2).
    """
    first = group[0]
    created = datetime.combine(as_of, time(12, 0), tzinfo=IST)
    rec_id = recommendations.record(
        db,
        capability="sourcing",
        kind=KIND,
        business_key=_key(lane),
        summary=priced.explanation,
        evidence=priced.evidence,
        engine_figures=priced.figures,
        actor=actor,
        rule_versions=dict(priced.rule_versions),
    )
    proposal_id = db.execute(
        text(
            "insert into consolidation_proposal (item_code, location_code, uom, supplier_code, legal_entity_code, "
            "price_basis, price_record_id, quote_no, rule_version, settings, options, recommended, figures, assumptions, "
            "risks, saving, explanation, explanation_source, recommendation_id, created_at, created_by) values "
            "(:item, :loc, :uom, :sup, :entity, :basis, :record, :quote, :version, cast(:settings as jsonb), "
            "cast(:options as jsonb), :recommended, cast(:figures as jsonb), cast(:assumptions as jsonb), "
            "cast(:risks as jsonb), :saving, :explanation, 'template', :rec, :created, :by) returning id"
        ),
        {
            "item": lane.item_code,
            "loc": lane.location,
            "uom": lane.uom,
            "sup": lane.supplier_code,
            "entity": lane.legal_entity,
            "basis": _price_basis(db, first, as_of),
            "record": first.price_record_id,
            "quote": first.quote_no,
            "version": rule.version,
            "settings": _json({**rule.as_settings(), "consolidate_before_touchless": hold_touchless(db)}),
            "options": _json(priced.options),
            "recommended": priced.recommended,
            "figures": _json(priced.figures),
            "assumptions": _json(priced.assumptions),
            "risks": _json(priced.risks),
            "saving": priced.saving,
            "explanation": priced.explanation,
            "rec": rec_id,
            "created": created,
            "by": actor.identity,
        },
    ).scalar_one()
    for line in group:
        db.execute(
            text(
                "insert into consolidation_line (proposal_id, request_no, request_line_no, qty, need_by, unit_price, "
                "est_price, state) values (:p, :r, :l, :q, :n, :u, :e, 'held')"
            ),
            {
                "p": proposal_id,
                "r": line.request_no,
                "l": line.line_no,
                "q": line.qty,
                "n": line.need_by,
                "u": line.price,
                "e": line.est_price,
            },
        )
    audit.record(
        db,
        actor,
        "sourcing.consolidation_proposed",
        "consolidation_proposal",
        proposal_id,
        after={
            "item": lane.item_code,
            "location": lane.location,
            "supplier": lane.supplier_code,
            "lines": [f"{c.request_no}/{c.line_no}" for c in group],
            "rule": rule.label,
            "window_days": rule.window_days,
            "options": {code: row["total"] for code, row in priced.options.items()},
            "recommended": priced.recommended,
            "saving": None if priced.saving is None else str(priced.saving),
            "recommendation": rec_id,
        },
        reason=(
            f"{len(group)} approved lines of {lane.item_code} at {lane.location} can be bought together from "
            f"{lane.supplier_code}"
        ),
        rule_version=rule.label,
    )
    return int(proposal_id)


def _json(value: Any) -> str:
    return json.dumps(value, default=str, sort_keys=True)


def suggest(db: Session, as_of: date, *, location: str | None = None, actor: Actor = SERVICE) -> SuggestResult:
    """Propose one order for each lane group within the window, and hold its lines. The caller commits.

    Nothing is proposed when the group is a single line, when the lane already has a proposal waiting (one live
    proposal per lane), or when the lines are already held. A group whose best workable way is buying the lines as they
    are, or whose saving is below the rule's minimum, is kept apart instead: its figures go to the audit log and its
    lines stay free. The advisory lock keeps the worker, the order job and the screen from proposing the same lane twice.
    """
    db.execute(text("select pg_advisory_xact_lock(hashtext('consolidation'))"))
    found = candidates(db, as_of, location)
    result = SuggestResult(excluded=found.excluded)
    live = _live(db)
    for lane in found.lanes:
        rule = rule_for(db, lane.item_code, lane.lines[0].category, lane.location, as_of)
        key = (lane.item_code, lane.location, lane.supplier_code)
        for group in _clusters(lane.lines, rule.window_days):
            if len(group) < 2:
                result.skipped.append(
                    f"{group[0].request_no}/{group[0].line_no}: only one line of {lane.item_code} at {lane.location} "
                    "in the window, so there is nothing to merge"
                )
                continue
            if key in live:
                result.skipped.append(
                    f"{lane.item_code} at {lane.location} from {lane.supplier_code}: a proposal already waits"
                )
                continue
            priced = price_group(db, lane, group, rule, as_of)
            if priced.suppress_reason is not None:
                _keep_apart(db, lane, group, rule, priced, actor)
                result.skipped.append(
                    f"{lane.item_code} at {lane.location} from {lane.supplier_code}: {priced.suppress_reason}"
                )
                continue
            result.proposals.append(_propose(db, lane, group, rule, as_of, actor, priced))
            result.held += len(group)
            live.add(key)
    return result


# ---- confirming and ordering -------------------------------------------------------------------


def _tenant(db: Session) -> str:
    slug = db.info.get("slug")
    if not slug:
        slug = tenants.slug_of(str(db.get_bind().engine.url.database or ""))
    if not slug:
        raise RuntimeError("a consolidation confirmation needs its company's database context")
    return str(slug)


def _requeue_released(db: Session, proposal_id: int) -> int:
    """Released lines are ordered normally, without the engine immediately holding the same group again."""
    numbers = list(
        db.execute(
            text(
                "select distinct request_no from consolidation_line where proposal_id = :p and state = 'released' "
                "order by request_no"
            ),
            {"p": proposal_id},
        ).scalars()
    )
    for request_no in numbers:
        worker.enqueue(
            _tenant(db),
            "order_request",
            {"request_no": request_no, "order_normally": True},
            key=f"consolidation-release:{proposal_id}:{request_no}",
        )
    return len(numbers)


def _held_group(db: Session, proposal: Any, on: date) -> tuple[Lane | None, list[Candidate], list[str]]:
    """The proposal's held lines as they stand now, and every reason the old basis no longer describes them."""
    held = db.execute(
        text(
            "select request_no, request_line_no from consolidation_line where proposal_id = :p and state = 'held' "
            "order by need_by, request_no, request_line_no"
        ),
        {"p": proposal["id"]},
    ).all()
    rows = db.execute(text(_CANDIDATES), {"loc": None, "proposal": proposal["id"]}).mappings().all()
    problems: list[str] = []
    seen: set[tuple[str, int]] = set()
    group: list[Candidate] = []
    for row in rows:
        key = (str(row["request_no"]), int(row["line_no"]))
        seen.add(key)
        line, why = _candidate(db, row, on, switch_on=True)
        if why is not None:
            problems.append(f"{key[0]}/{key[1]}: {why}")
        elif line is not None:
            if (
                line.item_code != proposal["item_code"]
                or line.location != proposal["location_code"]
                or line.supplier_code != proposal["supplier_code"]
                or line.uom != proposal["uom"]
            ):
                problems.append(f"{key[0]}/{key[1]} no longer belongs to this consolidation group")
            else:
                group.append(line)
    for request_no, line_no in held:
        if (str(request_no), int(line_no)) not in seen:
            problems.append(f"{request_no}/{line_no} is no longer an approved line awaiting sourcing")
    group.sort(key=lambda line: (line.need_by, line.request_no, line.line_no))
    if not group:
        problems.append("none of the held lines can be bought as proposed")
    first = group[0] if group else None
    lane = (
        Lane(
            str(proposal["item_code"]),
            proposal["uom"],
            str(proposal["location_code"]),
            str(proposal["supplier_code"]),
            proposal["legal_entity_code"],
            tuple(group),
        )
        if first is not None
        else None
    )
    return lane, group, problems


@workflows.basis(KIND)
def _basis(db: Session, key: str) -> workflows.Basis:
    """Work the proposal's figures out again from the held lines, prices, freight, facts and rules now on record."""
    waiting = None
    for row in db.execute(text("select * from consolidation_proposal where status = 'proposed'")).mappings():
        lane_key = _key(
            Lane(
                str(row["item_code"]),
                row["uom"],
                str(row["location_code"]),
                str(row["supplier_code"]),
                row["legal_entity_code"],
                (),
            )
        )
        if lane_key == key:
            waiting = row
            break
    if waiting is None:
        return workflows.Basis(workflows.hash_of({}), {}, [f"no consolidation proposal waits for {key}"])
    on = business_today()
    lane, group, problems = _held_group(db, waiting, on)
    if lane is None:
        return workflows.Basis(workflows.hash_of({}), {}, problems)
    try:
        rule = rule_for(db, lane.item_code, group[0].category, lane.location, on)
        facts = _facts(db, lane, group[0], on)
        if facts.gst_rate is None:
            problems.append("the item has no GST rate, so the order cannot be made")
        priced = price_group(db, lane, group, rule, on)
    except ConsolidationError as exc:
        problems.append(str(exc))
        return workflows.Basis(workflows.hash_of({}), {}, problems)
    return workflows.Basis(workflows.hash_of(priced.figures), priced.figures, problems)


def _source_of(line: Candidate) -> tuple[str, str | None, str | None]:
    if line.quote_no:
        return "award", line.quote_no, line.quote_no
    return "direct", line.contract_code or line.route, None


def place_consolidated(
    db: Session,
    tenant: str,
    proposal: Any,
    option: str,
    group: Sequence[Candidate],
    actor: Actor,
    *,
    as_of: date,
) -> ordering.OrderResult:
    """Make the chosen option's orders from the ordinary order writer, then send each for its approval.

    B, C and D make one order with one line per delivery date. A deliberately makes one order per line, exactly as buying
    separately would. Every line carries its request sources and allocations; lane freight is a PO charge, while ordering
    and holding costs never reach an order."""
    if not group:
        raise ConsolidationError("the consolidation group has no lines to order")
    lane = Lane(
        str(proposal["item_code"]),
        proposal["uom"],
        str(proposal["location_code"]),
        str(proposal["supplier_code"]),
        proposal["legal_entity_code"],
        tuple(group),
    )
    rule = rule_for(db, lane.item_code, group[0].category, lane.location, as_of)
    facts = _facts(db, lane, group[0], as_of)
    if facts.gst_rate is None:
        raise ConsolidationError("the item has no GST rate, so the order cannot be made", 422)
    basis = price_basis(db, lane, group, facts, as_of)
    candidates = [
        fc.Candidate(line.request_no, line.line_no, line.qty, line.need_by, line.price, facts.shelf_life_days,
                     line.cost_centre_code, line.gl_code)
        for line in group
    ]  # fmt: skip
    deliveries = fc.deliveries(option, candidates, group_days=rule.group_days)
    po_groups = [[delivery] for delivery in deliveries] if option == "A" else [list(deliveries)]
    by_line = {(line.request_no, line.line_no): line for line in group}
    first_request = min(group, key=lambda line: (line.need_by, line.request_no, line.line_no))
    req = dict(
        db.execute(text("select * from request where no = :n"), {"n": first_request.request_no}).mappings().one()
    )
    result = ordering.OrderResult(first_request.request_no)
    created: list[tuple[str, bool]] = []
    for po_deliveries in po_groups:
        order_qty = sum((delivery.qty for delivery in po_deliveries), ZERO)
        unit_price = fc.price_at(basis.breaks, order_qty)
        freight = (
            ZERO
            if basis.freight_included or basis.freight_per_delivery is None
            else round_money(basis.freight_per_delivery * len(po_deliveries))
        )
        ready: list[ordering.ReadyLine] = []
        for delivery in po_deliveries:
            sources: list[ordering.ReadySource] = []
            for delivered in delivery.lines:
                line = by_line[(delivered.request_no, delivered.line_no)]
                source, source_ref, quote_no = _source_of(line)
                sources.append(
                    ordering.ReadySource(
                        line.request_no,
                        line.line_no,
                        line.qty,
                        line.need_by,
                        line.est_price,
                        line.cost_centre_code,
                        line.gl_code,
                        source,
                        source_ref,
                        quote_no,
                    )
                )
            leading = min(
                sources, key=lambda source: (source.need_by or date.max, source.request_no, source.request_line_no)
            )
            kinds = {source.source for source in sources}
            refs = {source.source_ref for source in sources}
            only_ref = next(iter(refs)) if len(refs) == 1 else None
            quotes = {source.quote_no for source in sources if source.quote_no}
            gls = {source.gl_code for source in sources}
            base_qtys = [by_line[(line.request_no, line.line_no)].base_qty for line in delivery.lines]
            ready.append(
                ordering.ReadyLine(
                    request_no=leading.request_no,
                    request_line_no=leading.request_line_no,
                    item_code=lane.item_code,
                    name=group[0].name,
                    qty=delivery.qty,
                    uom=lane.uom,
                    base_qty=(
                        sum((value for value in base_qtys if value is not None), ZERO)
                        if any(value is not None for value in base_qtys)
                        else None
                    ),
                    est_price=leading.est_price,
                    need_by=delivery.date,
                    gl_code=next(iter(gls)) if len(gls) == 1 else None,
                    category=group[0].category,
                    location=lane.location,
                    supplier_code=lane.supplier_code,
                    unit_price=unit_price,
                    gst_rate=facts.gst_rate,
                    source=next(iter(kinds)) if len(kinds) == 1 else "direct",
                    source_ref=only_ref or "",
                    quote_no=next(iter(quotes)) if len(quotes) == 1 else None,
                    price_record_id=group[0].price_record_id,
                    delivery_date=delivery.date,
                    sources=tuple(sources),
                    consolidation_proposal_id=int(proposal["id"]),
                    buyer_user=int(actor.id),
                    charges=(("freight", freight),) if delivery is po_deliveries[0] and freight > 0 else (),
                    quote_charges=False,
                )
            )
        outcome = ordering._create_po(  # noqa: SLF001 - the shared writer owns PO, source, allocation and audit writes
            db, tenant, req, lane.supplier_code, ready, as_of, actor, result
        )
        if outcome is None:
            db.rollback()
            raise ConsolidationError("; ".join(result.skipped) or "the consolidated order could not be made", 422)
        created.append(outcome)
    expected = Decimal(proposal["options"][option]["order_total"])
    actual = sum(
        (
            Decimal(row[0])
            for row in db.execute(text("select total from po where no = any(:p)"), {"p": [p for p, _ in created]})
        ),
        ZERO,
    )
    if actual != expected:
        db.rollback()
        raise ConsolidationError(
            f"the order total {format_inr(actual)} no longer matches option {option}'s {format_inr(expected)}"
        )
    db.commit()
    for po_no, held in created:
        if held:
            continue
        status = order_workflow.submit(db, tenant, po_no, actor, today=as_of)
        (result.approved if status == "approved" else result.held if status == "held" else result.waiting).append(po_no)
    return result


def confirm(db: Session, actor: Actor, proposal_id: int, option: str, reason: str | None) -> ordering.OrderResult:
    """A buyer confirms one feasible option; stale figures are superseded and priced again, never ordered."""
    chosen = (option or "").strip().upper()
    why = (reason or "").strip()
    if actor.kind != "user" or not actor.id.isdigit():
        db.rollback()
        raise ConsolidationError("only a buyer may confirm a consolidation proposal", 403)
    user_id = int(actor.id)
    db.execute(text("select pg_advisory_xact_lock(hashtext('consolidation'))"))
    row = (
        db.execute(text("select * from consolidation_proposal where id = :i for update"), {"i": proposal_id})
        .mappings()
        .first()
    )
    if row is None:
        db.rollback()
        raise ConsolidationError(f"consolidation proposal {proposal_id} does not exist", 404)
    if row["status"] != "proposed":
        db.rollback()
        raise ConsolidationError(f"consolidation proposal {proposal_id} is {row['status']}", 409)
    if chosen not in ("A", "B", "C", "D"):
        db.rollback()
        raise ConsolidationError("option X cannot be confirmed; choose A, B, C or D", 422)
    selected = row["options"].get(chosen)
    if selected is None or not selected["feasible"]:
        db.rollback()
        raises = "; ".join(selected["reasons"]) if selected else "unknown option"
        raise ConsolidationError(f"option {chosen} cannot be bought: {raises}", 409)
    if chosen != row["recommended"] and not why:
        db.rollback()
        raise ConsolidationError(f"a reason is needed to choose {chosen} when {row['recommended']} is recommended", 422)
    if not permissions.can(db, user_id, "po.create", location=row["location_code"]):
        db.rollback()
        raise ConsolidationError("your role does not allow po.create at this delivery location", 403)
    from p2p.approvals.workflow import org_code_of  # noqa: PLC0415 - the organisation link belongs to approvals

    me = org_code_of(db, user_id)
    requested = db.execute(
        text(
            "select distinct r.requester from request r join consolidation_line c on c.request_no = r.no "
            "where c.proposal_id = :p and c.state = 'held' and r.requester = :me"
        ),
        {"p": proposal_id, "me": me},
    ).first()
    if requested:
        db.rollback()
        raise ConsolidationError("the buyer who requested a held line cannot confirm its consolidation", 409)
    rec = recommendations.get(db, int(row["recommendation_id"])) if row["recommendation_id"] else None
    key = _key(
        Lane(
            str(row["item_code"]),
            row["uom"],
            str(row["location_code"]),
            str(row["supplier_code"]),
            row["legal_entity_code"],
            (),
        )
    )
    expected_hash = str(rec["basis_hash"]) if rec else workflows.hash_of(row["figures"] or {})
    fresh = workflows.revalidate(db, KIND, key, expected_hash)
    if isinstance(fresh, workflows.Stale):
        if rec:
            recommendations.mark_stale(db, int(rec["id"]), fresh.reason)
        _release(db, row, "superseded", actor, fresh.reason)
        suggest(db, business_today(), actor=actor)
        fresh_id = db.execute(
            text(
                "select id from consolidation_proposal where status = 'proposed' and item_code = :i "
                "and location_code = :l and supplier_code = :s order by id desc limit 1"
            ),
            {"i": row["item_code"], "l": row["location_code"], "s": row["supplier_code"]},
        ).scalar()
        if fresh_id is not None:
            db.execute(
                text("update consolidation_proposal set superseded_by = :n where id = :i"),
                {"n": fresh_id, "i": proposal_id},
            )
        db.commit()
        _requeue_released(db, proposal_id)
        raise ConsolidationError(f"the consolidation proposal is stale: {fresh.reason}", 409)
    lane, group, problems = _held_group(db, row, business_today())
    if lane is None or problems:
        db.rollback()
        raise ConsolidationError("; ".join(problems) or "the held lines cannot be ordered", 409)
    as_of = business_today()
    rule = rule_for(db, lane.item_code, group[0].category, lane.location, as_of)
    current = price_group(db, lane, group, rule, as_of).options[chosen]
    if not current["feasible"]:
        db.rollback()
        raise ConsolidationError(f"option {chosen} cannot be bought: {'; '.join(current['reasons'])}", 409)
    selected = current
    saving = None if selected["saving"] is None else Decimal(selected["saving"])
    db.execute(
        text(
            "update consolidation_proposal set status = 'confirmed', chosen = :c, saving = :s, confirmed_by_user = :u, "
            "confirmed_at = now(), decision_reason = :r where id = :i"
        ),
        {"c": chosen, "s": saving, "u": user_id, "r": why or None, "i": proposal_id},
    )
    db.execute(
        text("update consolidation_line set state = 'ordered' where proposal_id = :p and state = 'held'"),
        {"p": proposal_id},
    )
    if rec:
        recommendations.decide(db, int(rec["id"]), user_id, accepted=True, note=why or None)
    audit.record(
        db,
        actor,
        "sourcing.consolidation_confirmed",
        "consolidation_proposal",
        proposal_id,
        after={
            "chosen": chosen,
            "recommended": row["recommended"],
            "saving": saving,
            "comparison_total": selected["total"],
            "order_total": selected["order_total"],
            "goods": selected["goods"],
            "freight": selected["freight"],
            "gst": selected["gst"],
            "deliveries": selected["deliveries"],
        },
        reason=why or None,
        rule_version=row["settings"].get("rule"),
    )
    try:
        return place_consolidated(db, _tenant(db), row, chosen, group, actor, as_of=as_of)
    except Exception:
        db.rollback()
        raise


# ---- letting go -------------------------------------------------------------------------------


def _release(db: Session, proposal: Any, status: str, actor: Actor, reason: str) -> int:
    """Release the proposal's held lines and close it. The caller commits."""
    released = len(
        db.execute(
            text(
                "update consolidation_line set state = 'released' where proposal_id = :p and state = 'held' "
                "returning request_no"
            ),
            {"p": proposal["id"]},
        ).all()
    )
    db.execute(
        text("update consolidation_proposal set status = :s, decision_reason = :r where id = :i"),
        {"s": status, "r": reason, "i": proposal["id"]},
    )
    if proposal["recommendation_id"] is not None:
        recommendations.withdraw(db, int(proposal["recommendation_id"]), reason)
    audit.record(
        db,
        actor,
        f"sourcing.consolidation_{status}",
        "consolidation_proposal",
        proposal["id"],
        after={"status": status, "released": released},
        reason=reason,
    )
    return int(released)


def reject(db: Session, proposal_id: int, actor: Actor, reason: str) -> int:
    """A buyer rejects a proposal: its lines are released and ordered normally. Returns how many were released."""
    why = (reason or "").strip()
    if not why:
        raise ConsolidationError("a reason is needed to reject a consolidation proposal", 422)
    db.execute(text("select pg_advisory_xact_lock(hashtext('consolidation'))"))
    row = (
        db.execute(text("select * from consolidation_proposal where id = :i for update"), {"i": proposal_id})
        .mappings()
        .first()
    )
    if row is None:
        db.rollback()
        raise ConsolidationError(f"consolidation proposal {proposal_id} does not exist", 404)
    if row["status"] != "proposed":
        db.rollback()
        raise ConsolidationError(f"consolidation proposal {proposal_id} is {row['status']}", 409)
    released = _release(db, row, "rejected", actor, why)
    db.commit()
    _requeue_released(db, row["id"])
    return released


def lapse_expired(db: Session, as_of: date) -> list[int]:
    """The daily job: a proposal not confirmed within its rule's working days lapses and its lines are released."""
    db.execute(text("select pg_advisory_xact_lock(hashtext('consolidation'))"))
    lapsed: list[int] = []
    for row in db.execute(
        text(
            "select p.*, (p.created_at at time zone 'Asia/Kolkata')::date as created_on from consolidation_proposal p "
            "where p.status = 'proposed' order by p.id"
        )
    ).mappings():
        values = row["settings"] or {}
        days = int(values.get("expiry_working_days") or DEFAULT_EXPIRY_WORKING_DAYS)
        due = reference.calendar_for_location(db, row["location_code"]).add_working_days(row["created_on"], days)
        if as_of >= due:
            _release(
                db,
                row,
                "lapsed",
                Actor("rule", "consolidation"),
                f"not confirmed within {days} working days",
            )
            lapsed.append(int(row["id"]))
    db.commit()
    for proposal_id in lapsed:
        _requeue_released(db, proposal_id)
    return lapsed
