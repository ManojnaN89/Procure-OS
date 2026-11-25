"""Consolidation at sourcing (WP10, A11.2): which approved lines may wait to be bought together, and the hold on them.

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

A11.2 stops at the hold: the option table is left empty (`options` = `{}`) and no saving is claimed. A11.3 prices the
A/B/C/D/X options, and A11.4 confirms one and makes the order. Nothing here makes a purchase order or writes a price.
"""

import json
from dataclasses import dataclass, field
from datetime import date, datetime, time
from decimal import Decimal
from typing import Any

from sqlalchemy import text
from sqlalchemy.orm import Session

from p2p.agents import autonomy
from p2p.approvals import budget, rules
from p2p.formulas import touchless as tl
from p2p.formulas.calendar import IST
from p2p.formulas.combining import within_window
from p2p.formulas.money import round_money
from p2p.platform import audit, reference, settings
from p2p.platform.sod import Actor
from p2p.sourcing import documents

SERVICE = Actor("service", "sourcing")
SWITCH = "consolidate_before_touchless"  # org_setting: off means a touchless lane is never held (R9)
DEFAULT_EXPIRY_WORKING_DAYS = 2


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
    for row in db.execute(text(_CANDIDATES), {"loc": location}).mappings():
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


def _propose(db: Session, lane: Lane, group: list[Candidate], rule: Rule, as_of: date, actor: Actor) -> int:
    """One proposal for the group, with the rule it used, and a hold on each of its lines. The caller commits."""
    first = group[0]
    created = datetime.combine(as_of, time(12, 0), tzinfo=IST)
    proposal_id = db.execute(
        text(
            "insert into consolidation_proposal (item_code, location_code, uom, supplier_code, legal_entity_code, "
            "price_basis, price_record_id, quote_no, rule_version, settings, options, created_at, created_by) values "
            "(:item, :loc, :uom, :sup, :entity, :basis, :record, :quote, :version, cast(:settings as jsonb), "
            "cast('{}' as jsonb), :created, :by) returning id"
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
    proposal per lane), or when the lines are already held. The advisory lock keeps the worker, the order job and the
    screen from proposing the same lane twice.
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
            result.proposals.append(_propose(db, lane, group, rule, as_of, actor))
            result.held += len(group)
            live.add(key)
    return result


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
    return lapsed
