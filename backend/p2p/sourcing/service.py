"""Sourcing: how an approved request is bought, line by line.

Each line takes the first buying route (D37) that applies: a contract price in force with money left, a single-source
item, an emergency, a safe reorder from the known supplier, and otherwise a request for quotation (RFQ) sent to the
suppliers approved for its category. The three direct routes make an order without quotes; single source above the
threshold and every emergency wait for the purchase manager to agree. A buyer may tighten a route at once (send the
line to quotation); loosening it is a proposal. A deterministic service: the choices come from the price records, the
orders and receipts, the supplier master and the versioned route rule, never from a model.

Sending an RFQ puts a message in front of outside companies, so a buyer confirms every new RFQ before it goes out (D42):
the RFQ is prepared and a proposal `rfq.send` waits for a buyer, alone or with others at once (`confirm_many`). The
confirmation is kept on the RFQ (who, when, how) and `send_rfq` refuses an RFQ without one. 'rfq.send' can never be set
to automatic (agents/autonomy.py LOCKED); the reminders on a confirmed RFQ run by themselves.
"""

import json
import logging
import re
from collections.abc import Collection
from contextvars import ContextVar
from dataclasses import dataclass, field, replace
from datetime import date, datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import text
from sqlalchemy.orm import Session

from p2p.agents import autonomy, autopilot
from p2p.agents.autopilot_policy import business_date
from p2p.formulas.buying_route import Check, is_tighter, quotes_needed
from p2p.formulas.calendar import business_now, business_today
from p2p.formulas.contracts import ceiling_breach
from p2p.formulas.money import format_inr, format_qty
from p2p.formulas.sourcing import PriceOption, cap_reply_due, first_send_due, line_scope, pick_contract_price
from p2p.formulas.words import count
from p2p.masters import regions
from p2p.mrp import policy as mrp_policy
from p2p.orders import contracts as contract_usage
from p2p.platform import (
    audit,
    email_layout,
    emails,
    numbering,
    outbox,
    permissions,
    proposals,
    reference,
    task_lifecycle,
    worker,
)
from p2p.platform.read_memo import remembered
from p2p.platform.rows import rows as _rows
from p2p.platform.sod import Actor
from p2p.sourcing import documents, mrp_shares, notes, quote_sheet, rfq_document, route, templates
from p2p.sourcing import line_scope as scope
from p2p.suppliers import scoring

log = logging.getLogger(__name__)

D = Decimal
DECISION_TYPE = "rfq.send"
ROUTE_PERMISSION = "sourcing.route_approve"  # the purchase manager's: agree to direct buys and looser routes
SERVICE = Actor("service", "sourcing")


class SourcingError(Exception):
    pass


@dataclass
class LineOutcome:
    line_no: int
    item_code: str | None
    name: str
    qty: Decimal
    uom: str | None
    method: str  # contract, direct, rfq or manual
    reason: str
    supplier_code: str | None = None
    contract_code: str | None = None
    price: Decimal | None = None
    price_record_id: int | None = None  # the price (and so the contract price version) bought at
    rfq_no: str | None = None
    # the buying route (D37) and what it was based on
    route: str | None = None
    route_rule: str | None = None
    checks: tuple[Check, ...] = ()
    line_value: Decimal | None = None
    window_value: Decimal | None = None
    min_quotes: int = 0
    needs_agreement: bool = False  # a direct buy the purchase manager must agree to
    proposal_id: int | None = None
    path_case: str | None = None  # 'waiting': a contract fits but the market is lower; the buyer chooses A or B (D40)
    supplier_allocation: dict[str, Any] | None = None


@dataclass
class SourcingResult:
    request_no: str
    lines: list[LineOutcome] = field(default_factory=list)
    rfqs: list[str] = field(default_factory=list)
    sent: int = 0  # emails sent now
    proposals: list[int] = field(default_factory=list)  # RFQs waiting for a buyer to approve sending
    notes: list[str] = field(default_factory=list)
    autopilot_decision: autopilot.Decision | None = None
    quotation_groups: list[dict[str, Any]] = field(default_factory=list)

    def count(self, method: str) -> int:
        return sum(1 for line in self.lines if line.method == method)


@dataclass(frozen=True)
class Invitee:
    code: str
    name: str
    email: str
    contact: str | None
    history: int  # price records this supplier already has for the items asked about
    line_nos: tuple[int, ...] | None = None  # the RFQ lines it is asked for (line_scope); None means every line


# ---- settings ---------------------------------------------------------------------------------


def _org_setting(db: Session, key: str, default: str) -> str:
    value = db.execute(text("select value from org_setting where key = :k"), {"k": key}).scalar()
    return str(value) if value else default


@remembered
def _app_setting(db: Session, key: str, default: str) -> str:
    value = db.execute(text("select value from app_setting where key = :k"), {"k": key}).scalar()
    return str(value) if value else default


# ---- contract or quotation --------------------------------------------------------------------


def contract_options(
    db: Session, item_code: str, uom: str | None, as_of: date, location: str | None = None
) -> list[PriceOption]:
    """Contract prices for the item in force on the date at the delivery location: the price record (its active version)
    applies there (D44), and its contract and the supplier are valid. With no location (a report) every price counts.

    A price record without a contract is only a price list, not a commitment, so it does not count here.
    """
    rows = db.execute(
        text(
            "select pr.supplier_code, pr.contract_code, pr.price, coalesce(pr.min_qty, 0) as min_qty, pr.lead_days, pr.valid_to, pr.id "  # noqa: S608
            "from price_record pr join contract c on c.code = pr.contract_code join supplier s on s.code = pr.supplier_code "
            "where pr.item_code = :item and pr.uom is not distinct from :uom and pr.status = 'active' "
            "and pr.valid_from <= :d and (pr.valid_to is null or pr.valid_to >= :d) "
            "and c.status = 'active' and c.valid_from <= :d and (c.valid_to is null or c.valid_to >= :d) "
            f"and s.status = 'active' and pr.price is not null and {regions.price_in_scope('pr')} order by pr.id"
        ),
        {"item": item_code, "uom": uom, "d": as_of, "loc": location},
    ).all()
    return [PriceOption(r[0], r[1], r[2], r[3], r[4], r[5], r[6]) for r in rows]


def scoped_out(db: Session, item_code: str, uom: str | None, as_of: date, location: str | None) -> list[str]:
    """Contract prices in force that apply somewhere else, in words ('CNT-0001 applies in Maharashtra plants only')."""
    rows = db.execute(
        text(
            "select pr.contract_code, pr.location_code, pr.region_code from price_record pr "  # noqa: S608
            "join contract c on c.code = pr.contract_code where pr.item_code = :item and pr.uom is not distinct from :uom "
            "and pr.status = 'active' and pr.valid_from <= :d and (pr.valid_to is null or pr.valid_to >= :d) "
            "and c.status = 'active' and c.valid_from <= :d and (c.valid_to is null or c.valid_to >= :d) "
            f'and not {regions.price_in_scope("pr")} order by pr.contract_code collate "C", pr.id'
        ),
        {"item": item_code, "uom": uom, "d": as_of, "loc": location},
    ).all()
    words = regions.names(db)
    return list(dict.fromkeys(f"{r[0]} applies in {words.get(r[1] or r[2], r[1] or r[2])} only" for r in rows))


@remembered
def _supplier_name(db: Session, code: str) -> str:
    row = db.execute(text("select coalesce(trade_name, legal_name) from supplier where code = :c"), {"c": code}).first()
    return str(row[0]) if row else code


def _sourcing_mode(db: Session) -> str:
    """'compare' (the default: contract price, else a request for quotation) or 'best_vendor' (see _best_vendor)."""
    mode = _app_setting(db, "sourcing_mode", "compare")
    return mode if mode in ("compare", "best_vendor") else "compare"


def active_price_records(
    db: Session, item: str, uom: str | None, as_of: date, location: str | None
) -> list[dict[str, Any]]:
    """Price lists and contract rates in force for an active supplier, in the requested unit and scope."""
    return _rows(
        db,
        "select p.supplier_code, coalesce(s.trade_name, s.legal_name) as supplier, "  # noqa: S608
        "p.contract_code, p.price, coalesce(p.min_qty, 0) as min_qty, p.id, p.valid_to, p.location_code, p.region_code "
        "from price_record p join supplier s on s.code = p.supplier_code left join contract c on c.code = p.contract_code "
        "where p.item_code = :i and p.uom is not distinct from :u and p.status = 'active' and p.valid_from <= :d "
        "and p.price is not null and (p.valid_to is null or p.valid_to >= :d) and s.status = 'active' "
        "and (p.contract_code is null or (c.status = 'active' and c.valid_from <= :d and (c.valid_to is null or c.valid_to >= :d))) "
        f"and {regions.price_in_scope('p')}",
        i=item,
        u=uom,
        d=as_of,
        loc=location,
    )


def _best_vendor(db: Session, line: dict[str, Any], as_of: date, base: dict[str, Any]) -> LineOutcome | None:
    """In best-vendor mode a line whose item has prices on file goes straight to the best-scored supplier, without a quotation
    request: price against the others on offer, delivery and quality from the supplier's own record. The supplier must be
    one that could be asked (not sanctioned, has an email address, good documents) and a contract's ceiling must have room.
    Returns None when nobody qualifies, and the line is then sourced the usual way."""
    qty = Decimal(line["qty"])
    records = active_price_records(db, line["item_code"], line["uom"], as_of, line.get("delivery_location"))
    per_supplier: dict[str, dict[str, Any]] = {}
    for r in records:
        if r["min_qty"] > qty:
            continue  # the quantity does not reach this price break
        held = per_supplier.get(r["supplier_code"])
        if held is None or (r["min_qty"], -r["price"]) > (held["min_qty"], -held["price"]):
            per_supplier[r["supplier_code"]] = dict(r)
    sanctioned = _sanctioned_names(db)
    candidates: list[tuple[str, Decimal]] = []
    for code, opt in per_supplier.items():
        who = db.execute(
            text(
                "select legal_name, trade_name, (select c.email from supplier_contact c where c.supplier_code = s.code "
                "and c.email is not null limit 1) as email from supplier s where s.code = :c"
            ),
            {"c": code},
        ).one()
        if {str(who[0]).lower(), str(who[1] or "").lower()} & sanctioned or not who[2]:
            continue
        if not documents.check_supplier(db, code, as_of).ok:
            continue
        if opt["contract_code"]:
            use = contract_usage.usage(db, opt["contract_code"])
            if ceiling_breach(use.max_value, use.used, qty * D(opt["price"])) > 0 and use.max_value is not None:
                continue
        candidates.append((code, D(opt["price"])))
    ranked = scoring.rank(db, candidates, as_of)
    if not ranked:
        return None
    top = ranked[0]
    pick = per_supplier[top.supplier_code]
    return LineOutcome(
        **base,
        method="contract",
        supplier_code=top.supplier_code,
        contract_code=pick["contract_code"],
        price=top.price,
        price_record_id=pick["id"],
        reason=(
            f"Best vendor {_supplier_name(db, top.supplier_code)} of {len(ranked)} priced: score {top.total} "
            f"(price {top.price_score:.2f}, delivery {top.delivery:.2f}, quality {top.quality:.2f}), "
            f"{format_inr(top.price)} per {line['uom']}"
            + (f" on contract {pick['contract_code']}" if pick["contract_code"] else "")
        ),
    )


def _decide(
    db: Session,
    router: route.Router,
    line: dict[str, Any],
    emergency: bool,
    as_of: date,
    *,
    allow_best_vendor: bool = True,
) -> LineOutcome:
    """The buying route of the line (D37): contract, single source, emergency, safe reorder, else quotation."""
    base = {
        "line_no": line["line_no"],
        "item_code": line["item_code"],
        "name": line["name"],
        "qty": line["qty"],
        "uom": line["uom"],
    }
    if allow_best_vendor and line["item_code"] and _sourcing_mode(db) == "best_vendor":
        chosen = _best_vendor(db, line, as_of, base)
        if chosen is not None:
            chosen.route = "best_vendor"
            return chosen
    batch = router.batch if router.batch is not None and router.batch.as_of == as_of else None
    if line["item_code"]:
        on_contract = _on_contract(db, line, as_of, base, batch)
    else:
        on_contract = LineOutcome(
            **base, method="rfq", reason="A free-text line has no item, so no contract can cover it"
        )
    found = router.decide(line, on_contract.price, on_contract.reason, emergency)
    choice = found.choice
    outcome = (
        on_contract if choice.route == "contract" else LineOutcome(**base, method=_METHOD[choice.route], reason="")
    )
    outcome.route, outcome.route_rule, outcome.checks = choice.route, found.rule.version, choice.checks
    outcome.line_value, outcome.window_value, outcome.min_quotes = (
        found.line_value,
        found.window_value,
        choice.min_quotes,
    )
    outcome.needs_agreement = choice.needs_agreement
    if choice.route != "contract":
        outcome.reason = choice.reason
    if outcome.method == "direct":
        outcome.supplier_code, outcome.price = found.supplier_code, found.price
        if found.supplier_code is None or found.price is None:  # nobody known to buy from, or no price to buy at
            outcome.method = "manual"
            outcome.reason = (
                f"{choice.reason}; no supplier and price on file to buy from directly: a buyer has to source it"
            )
        else:
            name = batch.supplier_name(found.supplier_code) if batch else _supplier_name(db, found.supplier_code)
            outcome.reason = f"{choice.reason}; {name} at {format_inr(found.price)}"
    return outcome


_METHOD = {"single_source": "direct", "emergency": "direct", "reorder": "direct", "rfq": "rfq"}


def _on_contract(
    db: Session, line: dict[str, Any], as_of: date, base: dict[str, Any], batch: route.BatchFacts | None = None
) -> LineOutcome:
    """The contract the line can be bought on (method contract), or why not (method rfq). With a batch (a read-only
    preview of many lines) the options, document checks, contract use and words come from the batch instead."""
    options = (
        batch.contract_options(line["item_code"], line["uom"], line.get("delivery_location"))
        if batch
        else contract_options(db, line["item_code"], line["uom"], as_of, line.get("delivery_location"))
    )
    blocked: dict[str, list[str]] = {}
    for code in sorted({o.supplier_code for o in options}):
        docs = batch.docs.get(code) if batch else None
        if docs is None:
            docs = documents.check_supplier(db, code, as_of)
        if not docs.ok:
            blocked[code] = docs.blocking
    options = [o for o in options if o.supplier_code not in blocked]
    pick = pick_contract_price(options, line["qty"])
    if pick is None:
        if options:
            why = f"No contract price applies to a quantity of {format_qty(line['qty'])} (the first price break is higher)"
        elif blocked:
            why = "The contract supplier cannot be used: " + "; ".join(
                f"{code}: {', '.join(problems)}" for code, problems in blocked.items()
            )
        elif elsewhere := (
            batch.scoped_out(db, line["item_code"], line["uom"], line.get("delivery_location"))
            if batch
            else scoped_out(db, line["item_code"], line["uom"], as_of, line.get("delivery_location"))
        ):
            why = "No contract here: " + "; ".join(elsewhere)
        else:
            why = "No contract price in force for this item"
        return LineOutcome(**base, method="rfq", reason=why)
    use = batch.usage(pick.contract_code) if batch else None
    if use is None:
        use = contract_usage.usage(db, pick.contract_code)
    breach = ceiling_breach(use.max_value, use.used, Decimal(line["qty"]) * pick.price)
    if breach > 0 and use.max_value is not None:
        return LineOutcome(
            **base,
            method="rfq",
            reason=(
                f"Contract {pick.contract_code} has {format_inr(use.remaining or 0)} left of its ceiling of "
                f"{format_inr(use.max_value)}, not enough for this line"
            ),
        )
    until = f", in force until {pick.valid_to:%d %b %Y}" if pick.valid_to else ""
    return LineOutcome(
        **base,
        method="contract",
        supplier_code=pick.supplier_code,
        contract_code=pick.contract_code,
        price=pick.price,
        price_record_id=pick.record_id,
        reason=(
            f"Contract {pick.contract_code} with "
            f"{batch.supplier_name(pick.supplier_code) if batch else _supplier_name(db, pick.supplier_code)}: "
            f"{format_inr(pick.price)} per {line['uom']}{until}"
        ),
    )


# ---- who to ask -------------------------------------------------------------------------------


def eligible_suppliers(
    db: Session, category: str, item_codes: list[str], as_of: date, location: str | None = None
) -> tuple[list[Invitee], list[str]]:
    """Active suppliers approved for the category at the delivery location (D44) that have an email address and are not
    on the sanctions list.

    Those that already have prices for these items come first, then the rest by code, so the choice is repeatable.
    Returns the suppliers and a note for each one left out.
    """
    sanctioned = _sanctioned_names(db)
    rows = db.execute(
        text(
            "select s.code, s.legal_name, coalesce(s.trade_name, s.legal_name) as name, s.trade_name, "  # noqa: S608
            "(select c.email from supplier_contact c where c.supplier_code = s.code and c.email is not null "
            "   order by c.is_primary desc nulls last, c.id limit 1) as email, "
            "(select c.name from supplier_contact c where c.supplier_code = s.code and c.email is not null "
            "   order by c.is_primary desc nulls last, c.id limit 1) as contact, "
            "(select count(*) from price_record p where p.supplier_code = s.code and p.item_code = any(:items) "
            "and p.status = 'active') as history "
            "from supplier s join supplier_category sc on sc.supplier_code = s.code and sc.category_code = :cat "
            "and (sc.approved_from is null or sc.approved_from <= :d) "
            f"where s.status = 'active' and {regions.approved_in_scope('sc')} order by history desc, s.code"
        ),
        {"cat": category, "items": item_codes, "d": as_of, "loc": location},
    ).mappings()
    chosen: list[Invitee] = []
    notes: list[str] = []
    for r in rows:
        if {str(r["legal_name"]).lower(), str(r["trade_name"] or "").lower()} & sanctioned:
            notes.append(f"{r['code']} left out: matches the sanctions list")
        elif not r["email"]:
            notes.append(f"{r['code']} left out: no email address on file")
        elif not (docs := documents.check_supplier(db, r["code"], as_of)).ok:
            notes.append(f"{r['code']} left out: " + "; ".join(docs.blocking))
        else:
            chosen.append(Invitee(r["code"], r["name"], r["email"], r["contact"], int(r["history"])))
    return chosen, notes


def _sanctioned_names(db: Session) -> set[str]:
    names: set[str] = set()
    for name, aliases in db.execute(text("select name, aliases from sanction_entry")):
        names.add(str(name).lower())
        names.update(a.strip().lower() for a in str(aliases or "").split(";") if a.strip())
    return names


# ---- the run ----------------------------------------------------------------------------------


def source_request(
    db: Session,
    tenant: str,
    request_no: str,
    actor: Actor = SERVICE,
    *,
    as_of: date,
    dispatch: bool = True,
    queue_orders: bool = True,
    autopilot_attempt: tuple[datetime, str, str] | None = None,
    only_lines: Collection[int] | None = None,
) -> SourcingResult:
    """Decide how every open line of an approved request (or only the lines named) is bought, make the RFQs and send
    them (or propose sending)."""
    db.execute(text("select pg_advisory_xact_lock(hashtext('sourcing'))"))
    found = db.execute(text("select * from request where no = :n for update"), {"n": request_no}).mappings().first()
    if found is None:
        raise SourcingError(f"request {request_no} does not exist")
    req: dict[str, Any] = dict(found)
    if req["status"] != "approved":
        raise SourcingError(f"request {request_no} is {req['status']}; only an approved request can be sourced")
    lines = [
        dict(r)
        for r in db.execute(
            text(
                "select rl.line_no, rl.item_code, coalesce(i.name, rl.free_text) as name, rl.qty, rl.uom, rl.need_by, "
                "rl.est_price, i.standard_price, i.base_uom, "
                "coalesce(nullif(rl.category_code, ''), i.category_code) as category, "
                "coalesce(rl.delivery_location, r.ship_to_location) as delivery_location "
                "from request_line rl join request r on r.no = rl.request_no "
                "left join item i on i.code = rl.item_code where rl.request_no = :n "
                "and rl.status = 'open' and not exists (select 1 from sourcing_decision d "
                "where d.request_no = rl.request_no and d.line_no = rl.line_no) "
                "and (cast(:only as int[]) is null or rl.line_no = any(cast(:only as int[]))) order by rl.line_no"
            ),
            {"n": request_no, "only": sorted(only_lines) if only_lines is not None else None},
        ).mappings()
    ]
    result = SourcingResult(request_no)
    if not lines:
        db.rollback()
        return result

    router = route.Router(db, as_of)
    # one RFQ per category and delivery location (D44): who may be asked depends on where the goods go
    quote_lines: dict[tuple[str | None, str | None], list[tuple[dict[str, Any], LineOutcome]]] = {}
    for line in lines:
        share_rule = None
        if line["item_code"] and mrp_shares.is_mrp_buy(db, request_no, line["line_no"]):
            mrp_policy.lock(db)
            effective = mrp_policy.get_shares(db, line["item_code"], line["delivery_location"], as_of)
            if effective["shares"]:
                share_rule = effective
        outcome = _decide(
            db,
            router,
            line,
            req["priority"] == "emergency",
            as_of,
            allow_best_vendor=autopilot_attempt is None and share_rule is None,
        )
        if share_rule:
            buying_rule = route.rule_for(db, line["category"], as_of)
            outcome = LineOutcome(
                outcome.line_no,
                outcome.item_code,
                outcome.name,
                outcome.qty,
                outcome.uom,
                "rfq",
                f"MRP supplier share rule v{share_rule['revision']} requires qualifying quotes",
                route="rfq",
                route_rule=buying_rule.version,
                checks=outcome.checks,
                line_value=outcome.line_value,
                window_value=outcome.window_value,
                min_quotes=quotes_needed(outcome.window_value or Decimal(req["total_value"]), buying_rule),
            )
            line["mrp_shares"] = True
        result.lines.append(outcome)
        if outcome.method == "rfq":
            quote_lines.setdefault((line["category"], line["delivery_location"]), []).append((line, outcome))

    if autopilot_attempt is not None:
        now, attempt_key, case = autopilot_attempt
        decision = autopilot.may_do(
            db,
            tenant,
            "source.route",
            case,
            subject={
                "type": "request",
                "ref": request_no,
                "version": req["version"],
                "location": req["ship_to_location"],
            },
            facts={
                "department": req["department_code"],
                "buying_route": [o.route for o in result.lines],
                "rules": [
                    {"ref": "buying_route", "version": o.route_rule, "resolved": o.route_rule is not None}
                    for o in result.lines
                ],
            },
            now=now,
            attempt_key=attempt_key,
        )
        result.autopilot_decision = decision
        if not decision.allowed:
            db.commit()
            return result

    for (category, location), group in quote_lines.items():
        _quotation(db, req, category, location, group, as_of, actor, result)

    for outcome in result.lines:
        _save_decision(db, request_no, outcome, as_of)
    for outcome in result.lines:
        if outcome.method == "contract" and outcome.route == "contract" and outcome.price_record_id:
            _hold_for_path(db, request_no, outcome, as_of)
    audit.record(
        db,
        actor,
        "sourcing.decide",
        "request",
        request_no,
        after={
            "contract": result.count("contract"),
            "direct": result.count("direct"),
            "rfq": result.count("rfq"),
            "manual": result.count("manual"),
            "rfqs": result.rfqs,
            "routes": {str(o.line_no): {"route": o.route, "rule": o.route_rule} for o in result.lines},
            "path_cases": [o.line_no for o in result.lines if o.path_case],
            "supplier_shares": {str(o.line_no): o.supplier_allocation for o in result.lines if o.supplier_allocation},
        },
    )
    for line, outcome in zip(lines, result.lines, strict=True):
        allocation = outcome.supplier_allocation
        if allocation and allocation["status"] == "stop" and outcome.item_code:
            mrp_shares.hold(
                db,
                tenant,
                f"{request_no}/{outcome.line_no}",
                outcome.item_code,
                line["delivery_location"],
                allocation,
                now=autopilot_attempt[0] if autopilot_attempt else business_now(),
            )
    notes.flush(db)
    for outcome in result.lines:
        if outcome.path_case:
            _path_task(db, tenant, request_no, outcome)

    for outcome in result.lines:
        if outcome.method == "direct" and outcome.needs_agreement:
            result.proposals.append(_propose_direct(db, tenant, request_no, outcome))
    if queue_orders and (
        result.count("contract") or any(o.method == "direct" and not o.needs_agreement for o in result.lines)
    ):
        worker.enqueue(tenant, "order_request", {"request_no": request_no})  # these lines can be ordered at once
    if dispatch:
        for rfq_no in result.rfqs:
            _dispatch(db, rfq_no, Decimal(req["total_value"]), actor, result)
    return result


def _hold_for_path(db: Session, request_no: str, outcome: LineOutcome, as_of: date) -> None:
    """The A/B test (D40 steps 3-5, formulas/path.py): a contract price above the market beyond every threshold, on a
    line that is not urgent, waits for the buyer; path B is recommended. Does not commit."""
    if not notes.is_path_case(db, request_no, outcome.line_no, as_of):
        return
    rec_id = notes.write_path_case(db, request_no, outcome.line_no, as_of)
    outcome.path_case = "waiting"
    outcome.reason += (
        "; held for the buyer: the market is lower, choose path A (buy on the contract) or B (ask for quotes)"
    )
    db.execute(
        text(
            "update sourcing_decision set path_case = 'waiting', path_recommendation_id = :r, reason = :why "
            "where request_no = :n and line_no = :l"
        ),
        {"r": rec_id, "why": outcome.reason, "n": request_no, "l": outcome.line_no},
    )


PATH_TASK = "path_case"
PATH_SLA_HOURS = 9  # one working day


def _path_task(db: Session, tenant: str, request_no: str, outcome: LineOutcome) -> int:
    from p2p.platform import tasks  # noqa: PLC0415 - tasks import the notification layer
    from p2p.sourcing import price_review  # noqa: PLC0415 - price reviews read this module

    return tasks.create_task(
        db, tenant, kind=PATH_TASK,
        title=f"Choose path A or B for {request_no} line {outcome.line_no} ({outcome.name or outcome.item_code})",
        assignee=price_review.buyer_for(db, tenant, outcome.item_code), sla_hours=PATH_SLA_HOURS,
        payload={"request_no": request_no, "line_no": outcome.line_no, "link": f"#/requisitions/{request_no}"},
        actor=SERVICE, email=False,
    )  # fmt: skip


class PathError(Exception):
    def __init__(self, message: str, status: int = 409) -> None:
        super().__init__(message)
        self.status = status


def decide_path(
    db: Session, tenant: str, request_no: str, line_no: int, chosen: str, user_id: int, *, reason: str | None,
    as_of: date,
) -> dict[str, Any]:  # fmt: skip
    """The buyer chooses path A (buy on the contract; a reason is required and the order is never touchless, D43) or
    path B (ask for quotes: an RFQ draft waiting for the send to be confirmed, D42). The case is checked again first."""
    from p2p.agents import recommendations  # noqa: PLC0415 - the agents read this module
    from p2p.platform import tasks, workflows  # noqa: PLC0415

    if chosen not in ("A", "B"):
        raise PathError("the path is A or B", 422)
    why = (reason or "").strip()
    if chosen == "A" and not why:
        raise PathError("a reason is needed to buy on the contract when the market is lower (path A)", 422)
    row = db.execute(
        text(
            "select path_case, path_recommendation_id from sourcing_decision where request_no = :n and line_no = :l "
            "for update"
        ),
        {"n": request_no, "l": line_no},
    ).first()
    if row is None:
        db.rollback()
        raise PathError(f"line {line_no} of {request_no} was not found", 404)
    if row[0] != "waiting":
        db.rollback()
        raise PathError(f"no A/B case waits on line {line_no} of {request_no}")
    rec_id = int(row[1])
    rec = recommendations.get(db, rec_id)
    key = f"{request_no}/{line_no}"
    got = workflows.revalidate(db, "path_case", key, str(rec["basis_hash"])) if rec else None
    if isinstance(got, workflows.Stale):
        _path_changed(db, tenant, request_no, line_no, rec_id, got.reason, as_of)
        raise PathError(f"the case changed: {got.reason}")
    figures = dict(rec["engine_figures"]) if rec else {}
    after = {"path": chosen, "contract": figures.get("contract"), "contract_price": figures.get("contract_price"),
             "market": figures.get("market"), "gap": figures.get("gap"), "gap_pct": figures.get("gap_pct"),
             "saving": figures.get("saving")}  # fmt: skip
    actor = Actor("user", str(user_id))
    audit.record(db, actor, "sourcing.path", "request", key, after=after, reason=why or None)
    out: dict[str, Any] = {"path": chosen}
    if chosen == "A":
        db.execute(
            text(
                "update sourcing_decision set path_case = 'chosen_a', path_confirmed_by = :u where request_no = :n "
                "and line_no = :l"
            ),
            {"u": user_id, "n": request_no, "l": line_no},
        )
        recommendations.decide(db, rec_id, user_id, accepted=False, note=why)
        db.commit()
        _complete_path_tasks(db, tasks, request_no, line_no, user_id)
        from p2p.orders import service as ordering  # noqa: PLC0415 - orders build on sourcing

        made = ordering.order_request(db, tenant, request_no, as_of=as_of)
        out["po_nos"] = made.pos
        return out
    recommendations.decide(db, rec_id, user_id, accepted=True, note=why or None)
    db.commit()
    changed = change_route(
        db, tenant, request_no, line_no, "rfq", actor, reason=why or "path B: ask for quotes, the market is lower",
        as_of=as_of,
    )  # fmt: skip
    db.execute(
        text(
            "update sourcing_decision set path_case = 'chosen_b', path_confirmed_by = :u, path_recommendation_id = :r "
            "where request_no = :n and line_no = :l"
        ),
        {"u": user_id, "r": rec_id, "n": request_no, "l": line_no},
    )
    db.commit()
    _complete_path_tasks(db, tasks, request_no, line_no, user_id)
    out["rfq_no"] = changed.get("rfq_no")
    return out


def _complete_path_tasks(db: Session, tasks: Any, request_no: str, line_no: int, user_id: int | None) -> None:
    for (task_id,) in db.execute(
        text(
            "select id from task where kind = :k and status in ('open', 'overdue') and payload->>'request_no' = :n "
            "and (payload->>'line_no')::int = :l"
        ),
        {"k": PATH_TASK, "n": request_no, "l": line_no},
    ).all():
        tasks.complete_task(db, int(task_id), user_id)


def _path_changed(db: Session, tenant: str, request_no: str, line_no: int, rec_id: int, why: str, as_of: date) -> None:
    """The case changed before the buyer's choice: the record goes stale and the engine tests the line again. Still a
    case: a fresh record waits. No case any more: the line is bought on the contract by the engine."""
    from p2p.agents import recommendations  # noqa: PLC0415
    from p2p.platform import tasks  # noqa: PLC0415

    recommendations.mark_stale(db, rec_id, why)
    if notes.is_path_case(db, request_no, line_no, as_of):
        fresh = notes.write_path_case(db, request_no, line_no, as_of)
        db.execute(
            text("update sourcing_decision set path_recommendation_id = :r where request_no = :n and line_no = :l"),
            {"r": fresh, "n": request_no, "l": line_no},
        )
        notes.flush(db)
        return
    db.execute(
        text("update sourcing_decision set path_case = null where request_no = :n and line_no = :l"),
        {"n": request_no, "l": line_no},
    )
    audit.record(db, SERVICE, "sourcing.path_closed", "request", f"{request_no}/{line_no}", reason=why)
    db.commit()
    _complete_path_tasks(db, tasks, request_no, line_no, None)
    worker.enqueue(tenant, "order_request", {"request_no": request_no})


@dataclass(frozen=True)
class DraftLine:
    """One line a new request for quotation asks about, and the request line behind it (none for a period RFQ)."""

    request_no: str | None
    request_line_no: int | None
    item_code: str | None
    description: str | None
    qty: Decimal
    uom: str | None
    need_by: date | None


def write_rfq(
    db: Session,
    actor: Actor,
    *,
    no: str,
    buyer: str | None,
    request_no: str | None,
    category: str | None,
    due: date,
    note: str | None,
    min_quotes: int,
    min_rule: str | None,
    location: str | None,
    lines: list[DraftLine],
    suppliers: list[Invitee],
    rfq_type: str = "commercial",
    after: dict[str, Any] | None = None,
    on: date | None = None,
) -> None:
    """Write a request for quotation with its lines and the suppliers asked, and record it. Does not commit or send.

    `request_no` is the request when one request is quoted; None for a period RFQ and for a combined one, whose lines
    each carry their own request. `rfq_type` is 'combined' when the lines come from several requests.
    """
    on = on or business_today()
    revision = _rfq_revision(db, on, request_no)
    need_by = min((line.need_by for line in lines if line.request_no and line.need_by is not None), default=None)
    if need_by is not None:
        due = cap_reply_due(due, need_by, reference.calendar_for_location(db, location))
    db.execute(
        text(
            "insert into rfq (no, buyer, request_no, category_code, due_date, status, note, min_quotes, min_quotes_rule, "
            "delivery_location, type, autopilot_policy_revision) values "
            "(:no, :buyer, :req, :cat, :due, 'draft', :note, :mq, :mqr, :loc, :type, :rev)"
        ),
        {
            "no": no, "buyer": buyer, "req": request_no, "cat": category, "due": due, "note": note, "mq": min_quotes,
            "mqr": min_rule, "loc": location, "type": rfq_type, "rev": revision,
        },
    )  # fmt: skip
    for n, line in enumerate(lines, start=1):
        db.execute(
            text(
                "insert into rfq_line (rfq_no, line_no, request_no, request_line_no, item_code, description, qty, uom, need_by) "
                "values (:r, :n, :req, :rl, :item, :d, :q, :u, :need)"
            ),
            {
                "r": no, "n": n, "req": line.request_no, "rl": line.request_line_no, "item": line.item_code,
                "d": line.description, "q": line.qty, "u": line.uom, "need": line.need_by,
            },
        )  # fmt: skip
    for s in suppliers:
        db.execute(
            text("insert into rfq_supplier (rfq_no, supplier_code, email, line_nos) values (:r, :s, :e, :l)"),
            {"r": no, "s": s.code, "e": s.email, "l": list(s.line_nos) if s.line_nos else None},
        )
    scoped = {s.code: list(s.line_nos) for s in suppliers if s.line_nos}
    audit.record(
        db, actor, "rfq.create", "rfq", no,
        after={
            **(after or {}), "category": category, "lines": len(lines),
            "suppliers": [s.code for s in suppliers], "due_date": due, **({"lines_asked": scoped} if scoped else {}),
        },
    )  # fmt: skip


def _quotation(
    db: Session,
    req: dict[str, Any],
    category: str | None,
    location: str | None,
    group: list[tuple[dict[str, Any], LineOutcome]],
    as_of: date,
    actor: Actor,
    result: SourcingResult,
) -> None:
    """Make one RFQ for the lines of one category, or mark the lines for a buyer when nobody can be asked."""

    def give_up(reason: str) -> None:
        for _, outcome in group:
            outcome.method, outcome.reason = "manual", reason
        result.notes.append(reason)

    if category is None:
        return give_up("No category to find suppliers for: a buyer has to source these lines")
    cat = db.execute(
        text("select name, min_quotes, buyer_user from item_category where code = :c"), {"c": category}
    ).first()
    min_quotes, min_rule = quotation_count(db, category, cat[1] if cat else None, group)
    wanted = max(int(_app_setting(db, "rfq_supplier_count", "3")), min_quotes)
    items = [line["item_code"] for line, _ in group if line["item_code"]]
    suppliers, left_out = eligible_suppliers(db, category, items, as_of, location)
    result.notes.extend(left_out)
    eligible = {supplier.code for supplier in suppliers}
    required: set[str] = set()
    remaining = []
    for line, outcome in group:
        if line.get("mrp_shares"):
            compatible = eligible if line["uom"] == line["base_uom"] else set()

            def can_invite(code: str, _qty: Decimal, matches: set[str] = compatible) -> bool:
                return code in matches

            allocation = mrp_shares.allocation_for(
                db,
                line["item_code"],
                location,
                line["qty"],
                as_of,
                can_invite,
            )
            outcome.supplier_allocation = allocation
            if allocation["status"] == "stop":
                outcome.method = "manual"
                outcome.reason = (
                    f"MRP supplier share rule v{allocation['revision']} stopped: {allocation['reason_code']}"
                )
                continue
            required.update(part["supplier_code"] for part in allocation["parts"])
        remaining.append((line, outcome))
    group = remaining
    if not group:
        return
    note = None
    if not suppliers:
        where = ""
        if location and int(db.execute(text("select count(*) from location")).scalar_one()) > 1:
            where = f" (for delivery at {regions.names(db).get(location, location)})"
        none_approved = f"No active supplier approved for category {category} with an email address{where}"
        if not _has_prospects(db, category):
            return give_up(none_approved)
        # a registered prospect of the category can still be invited (D-03 R1): the RFQ waits for the buyer to do so
        note = f"{none_approved}: invite a prospect"
        result.notes.append(note)
    invited = _asked_lines(
        db, sorted(suppliers, key=lambda supplier: supplier.code not in required), max(wanted, len(required)),
        group, min_quotes,
    )  # fmt: skip

    rfq_no = numbering.next_number(db, "rfq", as_of)
    response_days = _response_days(db, as_of, _rfq_revision(db, as_of, req["no"]))
    due = reference.calendar_for_location(db, location).add_working_days(
        as_of, response_days
    )  # the working days of the place the goods go to (its week and its state's holidays)
    if invited and len(invited) < min_quotes:
        note = f"Only {count(len(invited), 'supplier')} {'is' if len(invited) == 1 else 'are'} approved for {category}; at least {min_quotes} quotes are wanted"
        result.notes.append(note)
    write_rfq(
        db, actor, no=rfq_no, buyer=cat[2] if cat else None, request_no=req["no"], category=category, due=due,
        note=note, min_quotes=min_quotes, min_rule=min_rule, location=location,
        lines=[
            DraftLine(req["no"], line["line_no"], line["item_code"], line["name"], line["qty"], line["uom"], line["need_by"])
            for line, _ in group
        ],
        suppliers=invited, after={"request": req["no"]}, on=as_of,
    )  # fmt: skip
    for _, outcome in group:
        outcome.rfq_no, outcome.min_quotes = rfq_no, min_quotes
        outcome.reason = quotation_reason(outcome.reason, min_quotes) or ""
        outcome.checks = tuple(
            Check(c.test, c.passed, quotation_reason(c.detail, min_quotes) or "") if c.test == "rfq" else c
            for c in outcome.checks
        )
        outcome.reason = f"{outcome.reason}; quotes asked from {len(invited)} suppliers in {rfq_no}"
    result.rfqs.append(rfq_no)
    result.quotation_groups.append(
        {
            "no": rfq_no,
            "category": cat[0] if cat else category,
            "location": regions.names(db).get(location, location) if location else None,
            "suppliers": [s.name for s in invited],
        }
    )


def _asked_lines(
    db: Session, pool: list[Invitee], invited: int, group: list[tuple[dict[str, Any], LineOutcome]], min_quotes: int
) -> list[Invitee]:
    """The suppliers asked and the RFQ lines each is asked for (line_scope): only the items it can supply, every line
    when it has no record for any, and not a line enough suppliers already have a price for when it has none. Lines
    are numbered as `write_rfq` numbers them; an MRP share counts as a record and a price."""
    numbered = [(n, line["item_code"]) for n, (line, _) in enumerate(group, start=1)]
    records = scope.can_supply(db, [s.code for s in pool], numbered)
    priced = scope.priced(db, [s.code for s in pool], numbered)
    for n, (_, outcome) in enumerate(group, start=1):
        for part in (outcome.supplier_allocation or {}).get("parts", []):
            if part["supplier_code"] in records:  # an MRP share is a record and a price on file: never left out
                records[part["supplier_code"]] |= {n}
                priced[part["supplier_code"]] |= {n}
    chosen = line_scope(
        [n for n, _ in numbered], [(s.code, records[s.code]) for s in pool], invited, min_quotes, priced
    )
    by_code = {s.code: s for s in pool}
    return [replace(by_code[code], line_nos=nos) for code, nos in chosen.items()]


def _has_prospects(db: Session, category: str) -> bool:
    """A prospect registered for the category, who a buyer may invite to its RFQ."""
    return (
        db.execute(
            text(
                "select 1 from supplier s join supplier_category c on c.supplier_code = s.code "
                "where s.status = 'prospect' and c.category_code = :c limit 1"
            ),
            {"c": category},
        ).first()
        is not None
    )


def quotation_count(
    db: Session, category: str | None, category_min: int | None, group: list[tuple[dict[str, Any], LineOutcome]]
) -> tuple[int, str]:
    """How many quotes the RFQ wants and the rule that said so (R12): the category's minimum, else the company's
    default, raised by the buying route's value bands. Stored on the RFQ; every reader uses the stored value."""
    if category_min:
        count_, rule = int(category_min), f"category {category}"
    else:
        count_, rule = int(_org_setting(db, "min_quotes_default", "2")), "setting min_quotes_default"
    route_min = max((o.min_quotes for _, o in group), default=0)
    if route_min > count_:
        rules_used = sorted({o.route_rule for _, o in group if o.min_quotes == route_min and o.route_rule})
        count_, rule = route_min, ", ".join(rules_used) or "buying route"
    return count_, rule


def quotation_reason(reason: str | None, minimum: int | None) -> str | None:
    """Distinguish the buying band from the effective RFQ minimum, including on older decisions."""
    if reason and minimum:
        band = re.search(r"(quotation: [^;]*? in \d+ days) needs (\d+) quotes?\b", reason, flags=re.I)
        if band and int(band[2]) != minimum and "; company or category minimum:" not in reason:
            return (
                f"{reason[: band.start()]}{band[0]}; company or category minimum: {count(minimum, 'quote')}"
                f"{reason[band.end() :]}"
            )
        return reason
    return reason


def _save_decision(db: Session, request_no: str, outcome: LineOutcome, decided_on: date) -> None:
    """Write the line's decision with what it was based on; the line moves to sourcing unless a buyer has to act."""
    db.execute(
        text(
            "insert into sourcing_decision (request_no, line_no, method, supplier_code, contract_code, price, uom, rfq_no, "
            "reason, route, route_rule, checks, line_value, window_value, min_quotes, decided_on, needs_agreement, "
            "price_record_id) values (:n, :l, :m, :s, :c, :p, :u, :r, :why, :route, :rule, cast(:checks as jsonb), :lv, :wv, "
            ":mq, :on, :agree, :prid)"
        ),
        {
            "n": request_no,
            "l": outcome.line_no,
            "m": outcome.method,
            "s": outcome.supplier_code,
            "c": outcome.contract_code,
            "p": outcome.price,
            "u": outcome.uom,
            "r": outcome.rfq_no,
            "why": outcome.reason,
            "route": outcome.route,
            "rule": outcome.route_rule,
            "checks": json.dumps([c.as_json() for c in outcome.checks]),
            "lv": outcome.line_value,
            "wv": outcome.window_value,
            "mq": outcome.min_quotes or None,
            "on": decided_on,
            "agree": outcome.needs_agreement,
            "prid": outcome.price_record_id,
        },
    )
    db.execute(
        text("update request_line set status = :s where request_no = :n and line_no = :l"),
        {"s": "open" if outcome.method == "manual" else "sourcing", "n": request_no, "l": outcome.line_no},
    )


def _propose_direct(db: Session, tenant: str, request_no: str, outcome: LineOutcome) -> int:
    """A direct buy the purchase manager has to agree to before the order is made (rule 5)."""
    pid = proposals.propose(
        db,
        SERVICE,
        action="sourcing.agree_direct",
        summary=f"Agree to buy line {outcome.line_no} of {request_no} ({outcome.name}) directly: {outcome.reason}",
        payload={"tenant": tenant, "request_no": request_no, "line_no": outcome.line_no},
        required_permission=ROUTE_PERMISSION,
        value=outcome.line_value,
    )
    db.execute(
        text("update sourcing_decision set proposal_id = :p where request_no = :n and line_no = :l"),
        {"p": pid, "n": request_no, "l": outcome.line_no},
    )
    db.commit()
    return pid


@proposals.guard("sourcing.agree_direct")
def _direct_supplier_usable(db: Session, payload: dict[str, Any], actor: Actor) -> None:
    """The supplier may have been blocked (or its papers lapsed) since the line was proposed: the agreement is refused
    and the line stays with the buyer, instead of an order that the last approval would stop."""
    supplier = db.execute(
        text("select supplier_code from sourcing_decision where request_no = :n and line_no = :l"),
        {"n": payload["request_no"], "l": int(payload["line_no"])},
    ).scalar()
    if supplier and (problem := route.Router(db, business_today()).supplier_problem(str(supplier))):
        # stale, not a plain refusal: the proposal stays in the lists and approving it is refused
        raise proposals.StaleError(f"{problem}: the line cannot be bought directly; the buyer sources it another way")


@proposals.executor("sourcing.agree_direct")
def _direct_agreed(db: Session, payload: dict[str, Any], actor: Actor) -> dict[str, Any]:
    request_no, line_no = str(payload["request_no"]), int(payload["line_no"])
    audit.record(db, actor, "sourcing.direct_agreed", "request", f"{request_no}/{line_no}")
    db.commit()
    worker.enqueue(str(payload["tenant"]), "order_request", {"request_no": request_no})
    return {"request_no": request_no, "line_no": line_no}


# ---- a buyer changes the route ------------------------------------------------------------------


def _decision(db: Session, request_no: str, line_no: int) -> dict[str, Any]:
    row = (
        db.execute(
            text(
                "select d.*, rl.item_code, coalesce(i.name, rl.free_text) as name, rl.qty, rl.need_by, "
                "coalesce(nullif(rl.category_code, ''), i.category_code) as category, "
                "coalesce(rl.delivery_location, r.ship_to_location) as delivery_location, "
                "exists (select 1 from po_line p where p.request_no = d.request_no and p.request_line_no = d.line_no "
                "and p.status <> 'cancelled') as ordered from sourcing_decision d join request_line rl "
                "on rl.request_no = d.request_no and rl.line_no = d.line_no join request r on r.no = rl.request_no "
                "left join item i on i.code = rl.item_code "
                "where d.request_no = :n and d.line_no = :l for update of d"
            ),
            {"n": request_no, "l": line_no},
        )
        .mappings()
        .first()
    )
    if row is None:
        raise SourcingError(f"line {line_no} of {request_no} has no sourcing decision to change")
    if row["ordered"]:
        raise SourcingError(f"line {line_no} of {request_no} is already on an order")
    return dict(row)


def _replacement(old: dict[str, Any], method: str, reason: str) -> LineOutcome:
    """A new decision for the line that keeps what the route was based on (the value still counts in its window)."""
    return LineOutcome(
        line_no=old["line_no"],
        item_code=old["item_code"],
        name=old["name"],
        qty=old["qty"],
        uom=old["uom"],
        method=method,
        reason=reason,
        route_rule=old["route_rule"],
        checks=tuple(Check(c["test"], c["passed"], c["detail"]) for c in old["checks"] or []),
        line_value=old["line_value"],
        window_value=old["window_value"],
    )


def change_route(
    db: Session,
    tenant: str,
    request_no: str,
    line_no: int,
    new_route: str,
    actor: Actor,
    *,
    reason: str,
    as_of: date,
    supplier_code: str | None = None,
    price: Decimal | None = None,
    dispatch: bool = True,
) -> dict[str, Any]:
    """A buyer changes the route of a line not yet ordered. Tightening (to quotation) happens at once; loosening (a
    direct buy from a named supplier at a price) becomes a proposal for the purchase manager."""
    if not reason.strip():
        raise SourcingError("a reason is needed to change the route")
    old = _decision(db, request_no, line_no)
    was = str(old["route"] or old["method"])
    if new_route == "rfq":
        if not is_tighter(was, new_route):
            raise SourcingError(f"line {line_no} of {request_no} already goes to quotation")
        return _tighten(db, tenant, old, actor, reason, as_of, dispatch)
    if new_route != "direct":
        raise SourcingError(
            "a route can be changed to 'rfq' (tighter) or to 'direct' (looser, with the approver?s agreement)"
        )
    if not supplier_code or price is None or price <= 0:
        raise SourcingError("a direct buy needs a supplier and a price")
    if old["rfq_no"] and _rfq_status(db, old["rfq_no"]) != "draft":
        raise SourcingError(f"{old['rfq_no']} has gone to the suppliers: award it or cancel it instead")
    problem = route.Router(db, as_of).supplier_problem(supplier_code)
    if problem:
        raise SourcingError(f"cannot buy from {problem}")
    pid = proposals.propose(
        db,
        actor,
        action="sourcing.loosen_route",
        summary=(
            f"Buy line {line_no} of {request_no} ({old['name']}) directly from {_supplier_name(db, supplier_code)} at "
            f"{format_inr(price)} instead of by {was}: {reason}"
        ),
        payload={
            "tenant": tenant,
            "request_no": request_no,
            "line_no": line_no,
            "supplier_code": supplier_code,
            "price": str(price),
            "was": was,
            "reason": reason,
        },
        required_permission=ROUTE_PERMISSION,
        value=old["line_value"],
    )
    audit.record(
        db,
        actor,
        "sourcing.route_change_proposed",
        "request",
        f"{request_no}/{line_no}",
        before={"route": was},
        after={"route": "direct", "supplier": supplier_code, "price": price, "proposal": pid},
        reason=reason,
    )
    db.commit()
    return {"status": "proposed", "proposal_id": pid}


def _rfq_status(db: Session, rfq_no: str) -> str:
    return str(db.execute(text("select status from rfq where no = :n"), {"n": rfq_no}).scalar_one())


def _tighten(
    db: Session, tenant: str, old: dict[str, Any], actor: Actor, reason: str, as_of: date, dispatch: bool
) -> dict[str, Any]:
    request_no, was = str(old["request_no"]), str(old["route"] or old["method"])
    if old["proposal_id"]:
        proposals.withdraw(db, int(old["proposal_id"]), None, "the buyer sent the line to quotation instead")
        old = _decision(db, request_no, int(old["line_no"]))
    req = dict(db.execute(text("select * from request where no = :n"), {"n": request_no}).mappings().one())
    outcome = _replacement(old, "rfq", f"Buyer sent the line to quotation instead of {was}: {reason}")
    outcome.route = "rfq"
    if old["route_rule"]:
        outcome.min_quotes = quotes_needed(old["window_value"], route.rule_for(db, old["category"], as_of))
    db.execute(text("delete from sourcing_decision where id = :i"), {"i": old["id"]})
    result = SourcingResult(request_no)
    _quotation(db, req, old["category"], old["delivery_location"], [(old, outcome)], as_of, actor, result)
    _save_decision(db, request_no, outcome, old["decided_on"] or as_of)
    audit.record(
        db,
        actor,
        "sourcing.route_change",
        "request",
        f"{request_no}/{old['line_no']}",
        before={"route": was, "method": old["method"], "supplier": old["supplier_code"]},
        after={"route": "rfq", "method": outcome.method, "rfq": outcome.rfq_no, "min_quotes": outcome.min_quotes},
        reason=reason,
    )
    db.commit()
    if dispatch:
        for rfq_no in result.rfqs:
            _dispatch(db, rfq_no, Decimal(req["total_value"]), actor, result)
    return {"status": "changed", "method": outcome.method, "rfq_no": outcome.rfq_no, "proposals": result.proposals}


def declined_lines(db: Session, request_no: str) -> list[int]:
    """Lines a supplier's decline sent back to the buyer with no quotation request to go on: their order was cancelled
    and their decision is manual (orders/confirmation.py)."""
    return [
        int(line)
        for (line,) in db.execute(
            text(
                "select d.line_no from sourcing_decision d where d.request_no = :n and d.method = 'manual' "
                "and d.rfq_no is null and exists (select 1 from po_line_source s where s.request_no = d.request_no "
                "and s.request_line_no = d.line_no and s.status = 'cancelled') "
                "and not exists (select 1 from po_line_source s where s.request_no = d.request_no "
                "and s.request_line_no = d.line_no and s.status <> 'cancelled') order by d.line_no"
            ),
            {"n": request_no},
        )
    ]


def source_again(db: Session, tenant: str, request_no: str, actor: Actor, *, as_of: date) -> list[str]:
    """Ask for quotations again for the lines a supplier declined (the buyer's 'Create RFQ' on the request). Each goes
    to quotation by the same service as a buyer's route change. Returns the quotation requests made."""
    made: list[str] = []
    for line_no in declined_lines(db, request_no):
        done = change_route(
            db, tenant, request_no, line_no, "rfq", actor,
            reason="The supplier declined the order: asking for quotations again", as_of=as_of,
        )  # fmt: skip
        if done.get("rfq_no"):
            made.append(str(done["rfq_no"]))
    return made


@proposals.executor("sourcing.loosen_route")
def _loosen(db: Session, payload: dict[str, Any], actor: Actor) -> dict[str, Any]:
    """The purchase manager agreed: the line is bought directly from the named supplier at the price."""
    request_no, line_no = str(payload["request_no"]), int(payload["line_no"])
    old = _decision(db, request_no, line_no)
    if old["rfq_no"]:
        _take_off_rfq(db, str(old["rfq_no"]), request_no, line_no, actor)
    if old["proposal_id"]:
        proposals.withdraw(db, int(old["proposal_id"]), None, "the approver agreed to a direct buy instead")
        old = _decision(db, request_no, line_no)
    supplier, price = str(payload["supplier_code"]), Decimal(str(payload["price"]))
    outcome = _replacement(
        old,
        "direct",
        f"Buyer chose a direct buy from {_supplier_name(db, supplier)} at {format_inr(price)} instead of "
        f"{payload['was']}: {payload['reason']}; the approver agreed",
    )
    outcome.route, outcome.supplier_code, outcome.price = "direct", supplier, price
    db.execute(text("delete from sourcing_decision where id = :i"), {"i": old["id"]})
    _save_decision(db, request_no, outcome, old["decided_on"])
    audit.record(
        db,
        actor,
        "sourcing.route_change",
        "request",
        f"{request_no}/{line_no}",
        before={"route": payload["was"], "method": old["method"], "rfq": old["rfq_no"]},
        after={"route": "direct", "supplier": supplier, "price": price},
        reason=str(payload["reason"]),
    )
    db.commit()
    worker.enqueue(str(payload["tenant"]), "order_request", {"request_no": request_no})
    return {"request_no": request_no, "line_no": line_no, "supplier": supplier}


def _take_off_rfq(db: Session, rfq_no: str, request_no: str, line_no: int, actor: Actor) -> None:
    """Remove a line from an RFQ that has not gone out; an RFQ left empty is cancelled with its sending proposal."""
    rfq = db.execute(text("select status, proposal_id from rfq where no = :n for update"), {"n": rfq_no}).one()
    if rfq[0] != "draft":
        raise SourcingError(f"{rfq_no} has gone to the suppliers: award it or cancel it instead")
    db.execute(text("update sourcing_decision set rfq_no = null where rfq_no = :r and request_no = :n and line_no = :l"),
               {"r": rfq_no, "n": request_no, "l": line_no})  # fmt: skip
    db.execute(
        text("delete from rfq_line where rfq_no = :r and request_no = :n and request_line_no = :l"),
        {"r": rfq_no, "n": request_no, "l": line_no},
    )
    db.execute(  # a supplier asked only for lines no longer on the RFQ is not asked at all (line_scope)
        text(
            "delete from rfq_supplier s where s.rfq_no = :r and s.invited_at is null and s.line_nos is not null "
            "and not exists (select 1 from rfq_line l where l.rfq_no = s.rfq_no and l.line_no = any(s.line_nos))"
        ),
        {"r": rfq_no},
    )
    if db.execute(text("select count(*) from rfq_line where rfq_no = :r"), {"r": rfq_no}).scalar_one() == 0:
        db.execute(text("update rfq set status = 'cancelled' where no = :r"), {"r": rfq_no})
        audit.record(db, actor, "rfq.cancel", "rfq", rfq_no, reason="its only line is bought directly")
        if rfq[1]:
            db.commit()
            proposals.withdraw(db, int(rfq[1]), None, f"{rfq_no} was cancelled")


def _cancel_body(rfq_no: str, contact: str | None, company: str) -> str:
    return (
        f"Dear {contact or 'Sir or Madam'},\n\n"
        f"Thank you for your interest in our request for quotation {rfq_no}.\n\n"
        "We have cancelled this request and will not be placing an order against it, so there is no need to reply. "
        "We are sorry for any inconvenience, and we appreciate the time you may have spent preparing a quotation.\n\n"
        f"Regards,\nProcurement, {company}\n"
    )


LIVE_AWARD = "select 1 from award where rfq_no = :n and status in ('final', 'approved') and lapsed_at is null limit 1"


def has_live_award(db: Session, rfq_no: str) -> bool:
    """An award stands on the RFQ (final or approved, not lapsed): it can no longer be cancelled."""
    return db.execute(text(LIVE_AWARD), {"n": rfq_no}).first() is not None


def _line_proposals(db: Session, rfq_no: str) -> list[int]:
    """The pending proposals about the RFQ's lines: an agreement to a direct buy, a looser route asked for."""
    return [
        int(pid)
        for pid in db.execute(
            text(
                "select p.id from proposal p join sourcing_decision d on d.rfq_no = :n "
                "where p.status = 'pending' and (p.id = d.proposal_id or (p.action = 'sourcing.loosen_route' "
                "and p.payload->>'request_no' = d.request_no and p.payload->>'line_no' = d.line_no::text)) "
                "order by p.id"
            ),
            {"n": rfq_no},
        ).scalars()
    ]


def cancel_rfq(db: Session, rfq_no: str, actor: Actor, reason: str) -> dict[str, Any]:
    """Cancel a request RFQ that has no award, with a reason, and tell the invited suppliers. Commits, all at once.

    The RFQ's lines are freed (their sourcing decisions are removed and the lines go back to open, as `_tighten`
    leaves them), so the lines can be sourced again; each freed line is audited with the route and rule version it
    had, and its pending proposals are withdrawn first. Its sending proposal, if one still waits, is withdrawn. A period
    RFQ is cancelled by `period.cancel` (its suppliers get no mail, OP-11) and is refused here."""
    if not (reason or "").strip():
        raise SourcingError("a reason is needed to cancel")
    from p2p.orders import autopilot_release

    # the lock order of the other RFQ writers: its proposals (approving one locks it, then sends), the buying cases,
    # then the RFQ
    sending = db.execute(text("select proposal_id from rfq where no = :n"), {"n": rfq_no}).scalar()
    held = sorted({*_line_proposals(db, rfq_no), *([int(sending)] if sending is not None else [])})
    if held:
        db.execute(text("select id from proposal where id = any(:ids) order by id for update"), {"ids": held})
    autopilot_release.lock_cases(db, autopilot_release.rfq_cases(db, rfq_no))
    rfq = db.execute(text("select * from rfq where no = :n for update"), {"n": rfq_no}).mappings().first()
    if rfq is None:
        raise SourcingError(f"{rfq_no} does not exist")
    if rfq["kind"] == "period":
        raise SourcingError(f"{rfq_no} is a period RFQ: it is cancelled as a period RFQ")
    if actor.kind == "user":
        permissions.need(db, int(actor.id), "rfq.create", location=rfq["delivery_location"])
    if rfq["status"] not in ("draft", "sent"):
        raise SourcingError(f"{rfq_no} is {rfq['status'].replace('_', ' ')}: it can no longer be cancelled")
    if has_live_award(db, rfq_no):
        raise SourcingError(f"{rfq_no} already has an award: it cannot be cancelled")
    invited = db.execute(
        text(
            "select rs.supplier_code, rs.email, (select c.name from supplier_contact c where c.supplier_code = rs.supplier_code "
            "and lower(c.email) = lower(rs.email) limit 1) as contact from rfq_supplier rs where rs.rfq_no = :n "
            "and rs.invited_at is not null and not rs.declined and rs.email is not null order by rs.supplier_code"
        ),
        {"n": rfq_no},
    ).all()
    company = company_name(db)
    by = int(actor.id) if actor.kind == "user" else None
    db.execute(text("update rfq set status = 'cancelled' where no = :n"), {"n": rfq_no})
    for pid in _line_proposals(db, rfq_no):
        proposals.withdraw(db, pid, by, f"{rfq_no} was cancelled", commit=False)
    freed = (
        db.execute(
            text(
                "select request_no, line_no, route, method, route_rule, supplier_code, contract_code "
                "from sourcing_decision where rfq_no = :n order by request_no, line_no"
            ),
            {"n": rfq_no},
        )
        .mappings()
        .all()
    )
    for line in freed:
        audit.record(
            db, actor, "sourcing.line_freed", "request", f"{line['request_no']}/{line['line_no']}",
            before={"route": line["route"], "method": line["method"], "route_rule": line["route_rule"],
                    "supplier": line["supplier_code"], "contract": line["contract_code"], "rfq": rfq_no},
            after={"status": "open"}, reason=reason.strip(), rule_version=line["route_rule"],
        )  # fmt: skip
    db.execute(text("delete from sourcing_decision where rfq_no = :n"), {"n": rfq_no})
    for line in freed:
        db.execute(
            text(
                "update request_line set status = 'open' where request_no = :n and line_no = :l and status = 'sourcing'"
            ),
            {"n": line["request_no"], "l": line["line_no"]},
        )
    mailed: list[str] = []
    for supplier_code, address, contact in invited:
        code = str(supplier_code)
        emails.send_linked_email(
            db, str(address), f"Request for quotation {rfq_no} cancelled", _cancel_body(rfq_no, contact, company),
            linked_type="rfq", linked_ref=rfq_no, supplier_code=code,
        )  # fmt: skip
        mailed.append(code)
    audit.record(
        db, actor, "rfq.cancel", "rfq", rfq_no, before={"status": rfq["status"]},
        after={"suppliers": mailed, "mailed": len(mailed), "lines_freed": len(freed)}, reason=reason.strip(),
    )  # fmt: skip
    if rfq["proposal_id"] is not None:
        proposals.withdraw(db, int(rfq["proposal_id"]), by, f"{rfq_no} was cancelled", commit=False)
    emails.commit_and_send(db)
    from p2p.sourcing import closing  # noqa: PLC0415 - closing reads the quotes, which import this module

    closing.settle(db, rfq_no, "the RFQ was cancelled")
    return {"status": "cancelled", "mailed": len(mailed), "suppliers": mailed}


# ---- sending ----------------------------------------------------------------------------------


def invitation_options(db: Session, rfq: dict[str, Any], today: date) -> list[Invitee]:
    if rfq["status"] != "draft" or not rfq["category_code"]:
        return []
    items = [line["item_code"] for line in rfq_lines(db, rfq["no"]) if line["item_code"]]
    eligible, _ = eligible_suppliers(db, rfq["category_code"], items, today, rfq["delivery_location"])
    return eligible


def edit_invitees(db: Session, no: str, codes: list[str], user_id: int, today: date) -> int:
    # Match proposal approval's lock order if a send is already waiting.
    previous = db.execute(
        text(
            "select p.id, p.status from proposal p join rfq r on r.proposal_id = p.id where r.no = :n for update of p"
        ),
        {"n": no},
    ).first()
    found = db.execute(text("select * from rfq where no = :n for update"), {"n": no}).mappings().first()
    if found is None or found["status"] != "draft" or found["confirmed_at"] is not None:
        raise SourcingError("Only an unsent RFQ's invitations can be edited")
    permissions.need(db, user_id, "rfq.send", location=found["delivery_location"])
    if found["proposal_id"] != (previous.id if previous else None):
        raise SourcingError("The invitation changed. Reload the RFQ and try again")
    current = set(db.execute(text("select supplier_code from rfq_supplier where rfq_no = :n"), {"n": no}).scalars())
    wanted = set(codes)
    eligible = {row.code: row for row in invitation_options(db, dict(found), today)}
    if not wanted or wanted - current - eligible.keys():
        raise SourcingError("Choose at least one supplier from the eligible suppliers")
    if current == wanted and previous and previous.status == "pending":
        return len(wanted)
    for code in current - wanted:
        db.execute(
            text("delete from rfq_supplier where rfq_no = :n and supplier_code = :s and invited_at is null"),
            {"n": no, "s": code},
        )
    for code in wanted - current:
        db.execute(
            text("insert into rfq_supplier (rfq_no, supplier_code, email) values (:n, :s, :e)"),
            {"n": no, "s": code, "e": eligible[code].email},
        )
    actor = Actor("user", str(user_id))
    if previous and previous.status == "pending":
        proposals.withdraw(db, previous.id, user_id, "The buyer changed the suppliers to invite")
    audit.record(
        db,
        actor,
        "rfq.invitees.edit",
        "rfq",
        no,
        before={"suppliers": sorted(current)},
        after={"suppliers": sorted(wanted)},
    )
    confirm_send(db, no, actor)
    return len(wanted)


def addable_suppliers(db: Session, rfq_no: str, today: date) -> list[dict[str, Any]]:
    """Active suppliers that can still be added to an RFQ already out: eligible for its category and place (the same
    check as the first invitations) and not already invited. Empty unless the RFQ is out."""
    rfq = db.execute(text("select * from rfq where no = :n"), {"n": rfq_no}).mappings().first()
    if rfq is None or rfq["status"] != "sent" or not rfq["category_code"]:
        return []
    invited = {
        str(code)
        for code in db.execute(
            text("select supplier_code from rfq_supplier where rfq_no = :n"), {"n": rfq_no}
        ).scalars()
    }
    items = [str(line["item_code"]) for line in rfq_lines(db, rfq_no) if line["item_code"]]
    eligible, _notes = eligible_suppliers(db, str(rfq["category_code"]), items, today, rfq["delivery_location"])
    return [
        {"code": one.code, "name": one.name, "email": one.email, "history": one.history}
        for one in eligible
        if one.code not in invited
    ]


def left_out_suppliers(db: Session, rfq_no: str, today: date) -> list[dict[str, str]]:
    """Suppliers of the RFQ's category that cannot be asked, each with the reason in words (read only, for the picker):
    not active, or left out by the same checks as the invitations (sanctions, no email, documents)."""
    rfq = db.execute(text("select * from rfq where no = :n"), {"n": rfq_no}).mappings().first()
    if rfq is None or not rfq["category_code"]:
        return []
    items = [str(line["item_code"]) for line in rfq_lines(db, rfq_no) if line["item_code"]]
    _eligible, notes = eligible_suppliers(db, str(rfq["category_code"]), items, today, rfq["delivery_location"])
    reasons = dict(note.split(" left out: ", 1) for note in notes if " left out: " in note)
    rows = db.execute(
        text(
            "select s.code, coalesce(s.trade_name, s.legal_name) as name, s.status from supplier s "
            "join supplier_category sc on sc.supplier_code = s.code and sc.category_code = :cat order by s.code"
        ),
        {"cat": rfq["category_code"]},
    ).mappings()
    out = []
    for row in rows:
        reason = reasons.get(row["code"]) or (f"supplier is {row['status']}" if row["status"] != "active" else None)
        if reason:
            out.append({"code": str(row["code"]), "name": str(row["name"]), "reason": reason})
    return out


def add_supplier(db: Session, rfq_no: str, supplier_code: str, user_id: int, today: date) -> dict[str, Any]:
    """Add one active supplier to an RFQ already out and send it the same request the others got (D42 was confirmed
    when the RFQ went out). A draft's suppliers are changed with `edit_invitees` instead. Commits once, with the
    invitation queued (`send_rfq`): a refusal there leaves no supplier added."""
    from p2p.orders import autopilot_release

    autopilot_release.lock_cases(db, autopilot_release.rfq_cases(db, rfq_no))  # the lock order `send_rfq` keeps
    found = db.execute(text("select * from rfq where no = :n for update"), {"n": rfq_no}).mappings().first()
    if found is None:
        raise SourcingError(f"{rfq_no} does not exist")
    permissions.need(db, user_id, "rfq.send", location=found["delivery_location"])
    if found["status"] != "sent":
        raise SourcingError(
            f"{rfq_no} is {found['status']}; a supplier can be added only while the RFQ is out with the suppliers"
        )
    if found["confirmed_at"] is None:
        raise SourcingError(f"{rfq_no} has no buyer's confirmation: a supplier cannot be added to it (D42)")
    if found["due_date"] < today:
        raise SourcingError(f"{rfq_no} closed on {found['due_date']:%d %b %Y}: no supplier can be added to it")
    if not found["category_code"]:
        raise SourcingError(f"{rfq_no} has no category: no supplier can be added to it")
    if db.execute(
        text("select 1 from rfq_supplier where rfq_no = :n and supplier_code = :s"),
        {"n": rfq_no, "s": supplier_code},
    ).first():
        raise SourcingError(f"{supplier_code} is already invited to {rfq_no}")
    status = db.execute(text("select status from supplier where code = :c"), {"c": supplier_code}).scalar()
    if status is None:
        raise SourcingError(f"supplier {supplier_code} does not exist")
    if status != "active":
        raise SourcingError(f"{supplier_code} is {status}, not an active supplier")
    chosen = next((row for row in addable_suppliers(db, rfq_no, today) if row["code"] == supplier_code), None)
    if chosen is None:
        raise SourcingError(
            f"{supplier_code} cannot be added to {rfq_no}: not approved for this category at this location, "
            "or its documents or email address are not in order"
        )
    db.execute(
        text("insert into rfq_supplier (rfq_no, supplier_code, email) values (:n, :s, :e)"),
        {"n": rfq_no, "s": supplier_code, "e": chosen["email"]},
    )
    actor = Actor("user", str(user_id))
    audit.record(
        db, actor, "rfq.supplier_add", "rfq", rfq_no,
        after={"supplier": supplier_code, "email": chosen["email"]},
    )  # fmt: skip
    sent = send_rfq(db, rfq_no, actor)
    return {"supplier_code": supplier_code, "email": str(chosen["email"]), "sent": sent}


def confirm_send(db: Session, rfq_no: str, actor: Actor) -> None:
    """Ask a buyer to confirm sending an RFQ that went out to nobody yet, once someone is invited to it."""
    row = db.execute(
        text(
            "select q.request_no, coalesce(r.total_value, (select sum(x.total_value) from request x "
            "join rfq_line l on l.request_no = x.no where l.rfq_no = q.no)) "
            "from rfq q left join request r on r.no = q.request_no where q.no = :n"
        ),
        {"n": rfq_no},
    ).one()
    _dispatch(db, rfq_no, Decimal(row[1] or 0), actor, SourcingResult(str(row[0] or rfq_no)))


def _dispatch(db: Session, rfq_no: str, value: Decimal, actor: Actor, result: SourcingResult) -> None:
    """Propose sending the RFQ: a buyer confirms it (D42). The gate is asked only for its words: it always refuses."""
    asked = db.execute(text("select count(*) from rfq_supplier where rfq_no = :r"), {"r": rfq_no}).scalar_one()
    if not asked:  # only prospects may be asked: nothing to send until the buyer invites one (confirm_send)
        return
    from p2p.agents import recommendations  # noqa: PLC0415 - the agents read this module

    gate = autonomy.gate(db, DECISION_TYPE, value=value, confidence=1.0)
    rec_id = notes.write_rfq_draft(db, rfq_no)  # why these suppliers, for the buyer who confirms (11b.2)
    pid = proposals.propose(
        db,
        SERVICE,
        action="rfq.send",
        summary=f"Send {rfq_no} to {count(asked, 'supplier')}: {gate.reason}",
        payload={"rfq_no": rfq_no, recommendations.KEY: rec_id},
        required_permission="rfq.send",
        risk="low",
        document="rfq",
    )
    recommendations.link_proposal(db, rec_id, pid)
    db.execute(text("update rfq set proposal_id = :p where no = :r"), {"p": pid, "r": rfq_no})
    notes.flush(db)
    result.proposals.append(pid)


def item_lines(lines: list[dict[str, Any]]) -> str:
    return "\n".join(
        f"{ln.get('line_no', n):>3}. {ln['description']}"
        + (f" ({ln['item_code']})" if ln["item_code"] else "")
        + f" - {format_qty(ln['qty'])} {ln['uom'] or ''}".rstrip()
        + (f" - needed by {ln['need_by']:%d %b %Y}" if ln["need_by"] else "")
        for n, ln in enumerate(lines, start=1)
    )


def company_name(db: Session) -> str:
    return str(
        db.execute(text("select coalesce(short_name, legal_name) from company limit 1")).scalar() or "Our company"
    )


def deliver_to(db: Session, rfq: dict[str, Any]) -> str:
    """Where the RFQ's goods go: its own delivery location (a period RFQ has no request), else its request's."""
    return str(
        db.execute(
            text(
                "select l.name from location l where l.code = coalesce(cast(:loc as text), "
                "(select r.ship_to_location from request r where r.no = :n))"
            ),
            {"loc": rfq.get("delivery_location"), "n": rfq.get("request_no")},
        ).scalar()
        or "as agreed"
    )


def items_text(rfq: dict[str, Any], lines: list[dict[str, Any]]) -> str:
    """The item block of a mail: for a period RFQ it opens with the fixed sentence on the period (D20: no model)."""
    listed = item_lines(lines)
    if rfq.get("kind") == "period" and rfq.get("period_from") and rfq.get("period_to"):
        return f"{templates.period_sentence(rfq['period_from'], rfq['period_to'])}\n\n{listed}"
    return listed


def rfq_lines(db: Session, rfq_no: str) -> list[dict[str, Any]]:
    """The RFQ's lines as stored, in order: what the invitation mail, the Excel quote form and the pages read.

    A line of a combined RFQ keeps its own request; `consolidation_proposal_id` names the group it was taken from when
    a consolidation proposal held it (the link is read from `consolidation_line`, never stored on the RFQ).
    """
    return [
        dict(r)
        for r in db.execute(
            text(
                "select l.*, (select c.proposal_id from consolidation_line c where c.request_no = l.request_no "
                "and c.request_line_no = l.request_line_no order by c.proposal_id desc limit 1) as consolidation_proposal_id "
                "from rfq_line l where l.rfq_no = :n order by l.line_no"
            ),
            {"n": rfq_no},
        ).mappings()
    ]


def question_reply_draft(db: Session, rfq_no: str, contact: str | None, question: str) -> str:
    """A reply a buyer can start from when a supplier asks about an RFQ: the question, a promise of an answer and the
    facts of the request (reply-by date, delivery place, items). It is a draft; nothing is sent."""
    rfq = db.execute(text("select * from rfq where no = :n"), {"n": rfq_no}).mappings().one()
    lines = rfq_lines(db, rfq_no)
    return templates.render(
        templates.QUESTION_REPLY,
        {
            "contact": contact or "Sir or Madam",
            "company": company_name(db),
            "reference": rfq_no,
            "due_date": f"{rfq['due_date']:%d %b %Y}",
            "deliver_to": deliver_to(db, dict(rfq)),
            "items": items_text(dict(rfq), lines),
            "question": " ".join(question.split()),
        },
    )


def rfq_template(db: Session) -> str:
    """The company's own wording for the request, or the standard one when it has none (or the saved text is no good)."""
    saved = _org_setting(db, "rfq_email_template", "")
    return saved if saved.strip() and not templates.problems(saved) else templates.DEFAULT_RFQ_TEMPLATE


def _body(
    template: str, rfq: dict[str, Any], lines: list[dict[str, Any]], contact: str | None, company: str,
    details: rfq_document.Invitation,
) -> str:  # fmt: skip
    header, place = details.header, details.delivery
    wording = templates.render(
        template,
        {
            "contact": contact or "Sir or Madam",
            "company": company,
            "reference": str(rfq["no"]),
            "due_date": f"{rfq['due_date']:%d %b %Y}",
            "deliver_to": place.name,
            "items": items_text(rfq, lines),
            "validity": details.validity_days,
        },
    )
    facts = [
        f"Revision: {header.revision}",
        f"Quote by: {header.closing}",
        f"Incoterms 2020: {header.incoterms}",
        f"Buyer GSTIN: {place.gstin or details.company_gstin or 'To be confirmed'}",
        f"Place of supply: {place.state}",
        "Delivery address: " + ", ".join(filter(None, (place.name, place.address))),
        f"Payment terms: {details.payment}. Confirm or state your proposed terms.",
        templates.VALIDITY.format(days=details.validity_days),
        f"Our contact: {details.contact}",
    ]
    if rfq.get("delivery_terms"):
        facts.insert(3, f"Delivery terms: {rfq['delivery_terms']}")
    return "\n".join([
        wording.rstrip(), "", *facts, "", "Standard purchase terms", *details.terms, "", details.reply, "",
    ])  # fmt: skip


def form_name(rfq_no: str) -> str:
    """The Excel form's file name: the RFQ number first, so a saved file says which request it answers."""
    return f"{rfq_no}-quotation-form.xlsx"


@dataclass(frozen=True)
class Attachment:
    """A file the supplier will find on the mail, as the Preview lists it."""

    filename: str
    content_type: str
    size: int

    def as_json(self) -> dict[str, Any]:
        return {"filename": self.filename, "content_type": self.content_type, "size": self.size}


@dataclass(frozen=True)
class Preview:
    """What the buyer sees before confirming Send: the words and the files, exactly as they will go (D42)."""

    subject: str
    body: str
    attachments: list[Attachment]

    def as_json(self) -> dict[str, Any]:
        return {"subject": self.subject, "body": self.body, "attachments": [a.as_json() for a in self.attachments]}


@dataclass(frozen=True)
class Mail:
    """The mail one supplier gets: the template's words, that supplier's own copy of the request and the form."""

    rfq_no: str
    supplier_code: str
    subject: str
    body: str
    form: bytes
    pdf: bytes | None  # None when the page could not be made: the supplier still gets the form and the text
    revision: int

    def attachments(self) -> list[tuple[str, str, bytes]]:
        """The files in the order the mail carries them: this supplier's page, then the Excel form."""
        files: list[tuple[str, str, bytes]] = []
        if self.pdf:
            name = rfq_document.filename(self.rfq_no, self.supplier_code, self.revision)
            files.append((name, rfq_document.PDF_CONTENT_TYPE, self.pdf))
        return [*files, (form_name(self.rfq_no), quote_sheet.CONTENT_TYPE, self.form)]

    def preview(self) -> Preview:
        return Preview(self.subject, self.body, [Attachment(n, c, len(b)) for n, c, b in self.attachments()])


def invitation_mail(
    db: Session, rfq: dict[str, Any], lines: list[dict[str, Any]], supplier_code: str, contact: str | None,
    *, company: str, category: str | None = None, extended: bool = False,
) -> Mail:  # fmt: skip
    """One supplier's invitation or closing-date extension, with matching details in both attachments. It lists only
    the lines the supplier is asked for (line_scope)."""
    rfq_no = str(rfq["no"])
    lines = scope.for_supplier(db, rfq_no, supplier_code, lines)
    details = rfq_document.invitation(db, rfq, supplier_code)
    try:
        pdf: bytes | None = rfq_document.rfq_document(db, rfq_no, supplier_code, rfq=rfq, details=details)
    except Exception:  # noqa: BLE001 - a fault in the page must not stop the request reaching the supplier
        log.warning("the request for %s with %s could not be drawn", rfq["no"], supplier_code, exc_info=True)
        pdf = None
    subject = (
        f"Closing date extended: request for quotation {rfq_no}"
        if extended
        else templates.request_subject(rfq_no, category)
    )
    wording = templates.EXTENSION if extended else rfq_template(db)
    return Mail(
        rfq_no=rfq_no,
        supplier_code=supplier_code,
        subject=subject,
        body=_body(wording, rfq, lines, contact, company, details),
        form=quote_sheet.build(
            rfq, lines, company, {"code": supplier_code, "name": _supplier_name(db, supplier_code)},
            header=details.header,
        ),
        pdf=pdf,
        revision=details.header.revision,
    )  # fmt: skip


def _rfq_revision(db: Session, on: date, request_no: str | None) -> int | None:
    from p2p.agents.autopilot_policy import policy_in_force
    from p2p.sourcing.autopilot_buying import rfq_policy

    policy = policy_in_force(db, on)
    return rfq_policy(db, on)["revision"] if policy.enabled and not policy.trial_mode and request_no else None


def _response_days(db: Session, on: date, revision: int | None) -> int:
    from p2p.sourcing.autopilot_buying import rfq_policy

    return (
        rfq_policy(db, on, revision)["default_rfq_response_days"]
        if revision is not None
        else int(_org_setting(db, "default_rfq_response_days", "5"))
    )


def _rfq_need_by(db: Session, rfq_no: str) -> date | None:
    need_by: date | None = db.execute(
        text("select min(need_by) from rfq_line where rfq_no = :n and request_no is not null"), {"n": rfq_no}
    ).scalar()
    return need_by


def reply_due(db: Session, rfq: dict[str, Any], *, pending: bool, today: date | None = None) -> date:
    """Give suppliers the default reply window where the line need-by dates allow it."""
    if not pending or rfq["sent_at"] is not None:
        asked: date = rfq["due_date"]
        return asked
    today = today or business_today()
    days = _response_days(db, today, rfq.get("autopilot_policy_revision"))
    calendar = reference.calendar_for_location(db, rfq["delivery_location"])
    due = first_send_due(rfq["due_date"], today, days, calendar)
    return cap_reply_due(due, _rfq_need_by(db, rfq["no"]), calendar)


def preview_mail(db: Session, rfq_no: str, supplier_code: str) -> Preview:
    """The subject, the body and the attachments the mail to one supplier will carry. Nothing is written or sent, and the
    reply-by date is the one the sending will ask for."""
    found = db.execute(text("select * from rfq where no = :n"), {"n": rfq_no}).mappings().first()
    if found is None:
        raise SourcingError(f"{rfq_no} does not exist")
    rfq: dict[str, Any] = dict(found)
    invited = (
        db.execute(
            text(
                "select rs.invited_at, (select c.name from supplier_contact c where c.supplier_code = rs.supplier_code "
                "and c.email = rs.email order by c.is_primary desc nulls last, c.id limit 1) as contact "
                "from rfq_supplier rs where rs.rfq_no = :n and rs.supplier_code = :s"
            ),
            {"n": rfq_no, "s": supplier_code},
        )
        .mappings()
        .first()
    )
    if invited is None:
        raise SourcingError(f"{supplier_code} was not asked to quote on {rfq_no}")
    rfq["due_date"] = reply_due(db, rfq, pending=invited["invited_at"] is None)
    category = db.execute(text("select name from item_category where code = :c"), {"c": rfq["category_code"]}).scalar()
    return invitation_mail(
        db, rfq, rfq_document.lines(db, rfq_no, business_today()), supplier_code, invited["contact"],
        company=company_name(db), category=str(category) if category else None,
    ).preview()  # fmt: skip


def send_rfq(
    db: Session,
    rfq_no: str,
    actor: Actor = SERVICE,
    *,
    now: datetime | None = None,
    autopilot_decision: autopilot.Decision | None = None,
) -> int:
    """Email the RFQ to every invited supplier it has not invited yet. Returns how many emails were queued now.

    All in one transaction under the RFQ's lock (DF-28): a second call waits, then finds nobody left to invite. The mails
    leave right after the commit (platform/outbox.py); one that fails is shown on the supplier's row (`send_error`) and
    retried by the email job, and the others are not held up.
    """
    from p2p.orders import autopilot_release
    from p2p.sourcing import autopilot_buying

    cases = autopilot_release.rfq_cases(db, rfq_no)
    autopilot_release.lock_cases(db, cases)
    now = now or business_now()
    today = business_date(now)
    found = db.execute(text("select * from rfq where no = :n for update"), {"n": rfq_no}).mappings().first()
    if found is None:
        db.rollback()
        raise SourcingError(f"{rfq_no} does not exist")
    rfq: dict[str, Any] = dict(found)
    if rfq["status"] not in ("draft", "sent"):
        db.rollback()
        raise SourcingError(f"{rfq_no} is {rfq['status']} and cannot be sent")
    if rfq["confirmed_at"] is None and not (autopilot_decision and autopilot_decision.allowed):
        db.rollback()
        raise SourcingError(f"{rfq_no} has no buyer's confirmation: it is not sent (D42)")
    lines = rfq_document.lines(db, rfq_no, today)
    due_before = rfq["due_date"]
    company = company_name(db)
    category = db.execute(text("select name from item_category where code = :c"), {"c": rfq["category_code"]}).scalar()
    pending = db.execute(
        text(
            "select rs.supplier_code, rs.email, (select c.name from supplier_contact c where c.supplier_code = rs.supplier_code "
            "and c.email = rs.email limit 1) as contact from rfq_supplier rs where rs.rfq_no = :n and rs.invited_at is null "
            "order by rs.supplier_code"
        ),
        {"n": rfq_no},
    ).all()
    refused = _not_eligible(db, rfq, lines, [str(p[0]) for p in pending], today)
    if autopilot_decision:
        eligible = {
            code
            for check in autopilot_decision.checks
            if check.code == "supplier_ineligible"
            for code in check.evidence.get("eligible_invitees", [])
        }
        pending = [invite for invite in pending if str(invite[0]) in eligible]
    for code, why in refused.items():  # one supplier no longer eligible does not hold up the others (OP-26)
        db.execute(
            text("update rfq_supplier set send_error = :e where rfq_no = :n and supplier_code = :s"),
            {"e": f"not sent: {why}", "n": rfq_no, "s": code},
        )
    pending = [p for p in pending if str(p[0]) not in refused]
    if pending:
        rfq["due_date"] = reply_due(db, rfq, pending=True, today=today)
        if rfq["sent_at"] is None and rfq["due_date"] < today:
            db.rollback()
            raise SourcingError(f"{rfq_no} cannot be sent after its reply window. Review the required delivery dates.")
        db.execute(text("update rfq set due_date = :d where no = :n"), {"d": rfq["due_date"], "n": rfq_no})
    queued: list[str] = []
    kept = 0
    for code, email, contact in pending:
        mail = invitation_mail(
            db, rfq, lines, str(code), contact,
            company=str(company), category=str(category) if category else None,
        )  # fmt: skip
        pdf_id = rfq_document.keep(db, rfq_no, str(code), mail.pdf, version=mail.revision)
        kept += 1 if pdf_id else 0
        message_id = outbox.queue_email(
            db,
            to=email,
            subject=mail.subject,
            body=mail.body,
            html=email_layout.text_email(mail.subject, mail.body),
            linked_type="rfq",
            linked_ref=rfq_no,
            supplier_code=str(code),
            attachments=[(form_name(rfq_no), quote_sheet.CONTENT_TYPE, mail.form)],
            document_ids=[pdf_id] if pdf_id else [],
            reply_to=emails.plus_address("rfq", rfq_no, tenant=outbox.tenant_of(db)),
        )
        db.execute(
            text(
                "update rfq_supplier set invited_at = now(), send_error = null, message_id = :m "
                "where rfq_no = :n and supplier_code = :s"
            ),
            {"m": message_id, "n": rfq_no, "s": code},
        )
        autopilot_release.associate(
            db, "mail", message_id, cases, log_id=autopilot_decision.log_id if autopilot_decision else None
        )
        queued.append(message_id)
    if queued:
        db.execute(
            text("update rfq set status = 'sent', sent_at = coalesce(sent_at, now()) where no = :n"), {"n": rfq_no}
        )
    if queued or refused:  # a second sender finds nobody left to invite and records nothing
        audit.record(
            db, actor, "rfq.send", "rfq", rfq_no,
            before={"due_date": due_before},
            after={"queued": len(queued), "documents": kept, "due_date": rfq["due_date"], "not_sent": refused},
        )  # fmt: skip
    if queued and autopilot_decision:
        autopilot.record_phase(
            db,
            outbox.tenant_of(db),
            autopilot_decision,
            subject={"type": "rfq", "ref": rfq_no, "version": 1},
            phase="queued",
            now=now,
            message_ids=tuple(queued),
        )
    if queued:
        task_lifecycle.reconcile(db, actor, subject_type="rfq", ref=rfq_no)
    db.commit()  # one transaction: the RFQ stays locked until every invitation is queued
    if queued and rfq.get("autopilot_policy_revision"):
        autopilot_buying.schedule_close(outbox.tenant_of(db), rfq)
    outbox.send_now(outbox.tenant_of(db), queued, engine=db.get_bind().engine, now=now)  # then they leave
    return len(queued)


def _not_eligible(
    db: Session, rfq: dict[str, Any], lines: list[dict[str, Any]], codes: list[str], on: date
) -> dict[str, str]:
    """Invitees that no longer pass what they were invited under (an active supplier still eligible for the category
    here; a prospect still a prospect), with why. Checked at every sending, whatever the capability (11b.2)."""
    if not codes or not rfq["category_code"]:
        return {}
    items = [str(ln["item_code"]) for ln in lines if ln["item_code"]]
    eligible, notes_ = eligible_suppliers(db, rfq["category_code"], items, on, rfq["delivery_location"])
    ok = {e.code for e in eligible}
    out: dict[str, str] = {}
    for code in codes:
        status = db.execute(text("select status from supplier where code = :c"), {"c": code}).scalar()
        if status == "prospect" or code in ok:
            continue
        note = next((n for n in notes_ if n.startswith(f"{code} left out: ")), None)
        out[code] = (
            note.split(": ", 1)[1]
            if note
            else f"{code} is {status}"
            if status != "active"
            else "no longer approved here"
        )
    return out


# how a confirmation through the proposal is recorded: 'proposal', or 'bulk' while confirm_many approves
_VIA: ContextVar[str] = ContextVar("rfq_confirm_via", default="proposal")
BULK_LIMIT = 50


def confirm(db: Session, rfq_no: str, user_id: int, *, via: str = "proposal") -> None:
    """Record the buyer's confirmation to send the RFQ (D42), in the transaction that then sends it. An RFQ confirmed
    before keeps its first confirmation. Does not commit."""
    from p2p.orders import autopilot_release

    autopilot_release.lock_cases(db, autopilot_release.rfq_cases(db, rfq_no))
    row = db.execute(text("select status, confirmed_at from rfq where no = :n for update"), {"n": rfq_no}).first()
    if row is None:
        raise SourcingError(f"{rfq_no} does not exist")
    if row[0] not in ("draft", "sent"):
        raise SourcingError(f"{rfq_no} is {row[0]} and cannot be sent")
    if row[1] is not None:
        return
    db.execute(
        text("update rfq set confirmed_by = :u, confirmed_at = now(), confirmed_via = :v where no = :n"),
        {"u": user_id, "v": via, "n": rfq_no},
    )
    audit.record(db, Actor("user", str(user_id)), "rfq.confirm", "rfq", rfq_no, after={"via": via, "by": user_id})


@proposals.executor("rfq.send")
def _send_when_approved(db: Session, payload: dict[str, Any], actor: Actor) -> dict[str, Any]:
    """A buyer confirmed the proposal: the confirmation is recorded and the RFQ goes out, in one transaction."""
    if actor.kind != "user":
        raise SourcingError("only a person confirms sending an RFQ (D42)")
    confirm(db, str(payload["rfq_no"]), int(actor.id), via=_VIA.get())
    return {"sent": send_rfq(db, str(payload["rfq_no"]), actor)}


@dataclass(frozen=True)
class Confirmed:
    rfq_no: str
    status: str  # sent or refused
    sent: int = 0
    reason: str | None = None

    def as_json(self) -> dict[str, Any]:
        out: dict[str, Any] = {"rfq_no": self.rfq_no, "status": self.status, "sent": self.sent}
        return out | ({"reason": self.reason} if self.reason else {})


def confirm_many(db: Session, rfq_nos: list[str], user_id: int) -> list[Confirmed]:
    """A buyer confirms several RFQs at once: each one's waiting proposal is approved (the same permission, segregation
    and expiry checks as one by one). One RFQ's refusal does not stop the others."""
    if not rfq_nos:
        raise SourcingError("name at least one RFQ to send")
    if len(rfq_nos) > BULK_LIMIT:
        raise SourcingError(f"at most {BULK_LIMIT} RFQs are confirmed at once")
    if not permissions.can_anywhere(db, user_id, DECISION_TYPE):
        raise permissions.PermissionDenied(f"role does not allow {DECISION_TYPE}")
    return [_confirm_one(db, rfq_no, user_id) for rfq_no in dict.fromkeys(rfq_nos)]


def _confirm_one(db: Session, rfq_no: str, user_id: int) -> Confirmed:
    db.rollback()
    row = db.execute(
        text(
            "select q.status, q.proposal_id, p.status from rfq q left join proposal p on p.id = q.proposal_id "
            "where q.no = :n"
        ),
        {"n": rfq_no},
    ).first()
    if row is None:
        return Confirmed(rfq_no, "refused", reason=f"{rfq_no} does not exist")
    if row[1] is None or row[2] != "pending":
        why = "it was sent already" if row[0] != "draft" else "no sending of it waits for a buyer"
        return Confirmed(rfq_no, "refused", reason=f"{rfq_no}: {why}")
    token = _VIA.set("bulk")
    try:
        proposals.approve(db, int(row[1]), user_id)
    except (proposals.ProposalError, permissions.PermissionDenied) as exc:
        db.rollback()
        return Confirmed(rfq_no, "refused", reason=str(exc))
    finally:
        _VIA.reset(token)
    execution, result = db.execute(text("select execution, result from proposal where id = :i"), {"i": row[1]}).one()
    if execution != "ok":
        return Confirmed(rfq_no, "refused", reason=str((result or {}).get("error") or "not sent"))
    return Confirmed(rfq_no, "sent", sent=int((result or {}).get("sent") or 0))


def sweep(
    db: Session, tenant: str, *, as_of: date, actor: Actor = SERVICE, dispatch: bool = True
) -> list[SourcingResult]:
    """Source every approved request that still has lines without a decision (a retry, and the safety net for jobs lost)."""
    numbers = [
        r[0]
        for r in db.execute(
            text(
                "select distinct r.no from request r join request_line rl on rl.request_no = r.no "
                "where r.status = 'approved' and rl.status = 'open' and not exists "
                "(select 1 from sourcing_decision d where d.request_no = rl.request_no and d.line_no = rl.line_no) "
                "order by r.no"
            )
        )
    ]
    return [source_request(db, tenant, no, actor, as_of=as_of, dispatch=dispatch) for no in numbers]


def quotation_groups_for_request(db: Session, request_no: str) -> list[dict[str, Any]]:
    """Read the current groups and invitees, including RFQs made before the split summary existed."""
    locations = regions.names(db)
    return [
        {
            "no": no,
            "category": category,
            "location": locations.get(location, location) if location else None,
            "suppliers": suppliers,
        }
        for no, category, location, suppliers in db.execute(
            text("""
                select q.no, coalesce(c.name, q.category_code), q.delivery_location, array(
                    select coalesce(s.trade_name, s.legal_name) from rfq_supplier i
                    join supplier s on s.code = i.supplier_code where i.rfq_no = q.no order by s.code
                ) from rfq q left join item_category c on c.code = q.category_code
                where q.status <> 'cancelled' and (q.request_no = :no or exists (
                    select 1 from rfq_line l where l.rfq_no = q.no and l.request_no = :no
                )) order by q.created_at, q.no
                """),
            {"no": request_no},
        )
    ]


def summary(result: SourcingResult) -> dict[str, Any]:
    response = {
        "request": result.request_no,
        "contract": result.count("contract"),
        "direct": result.count("direct"),
        "rfq": result.count("rfq"),
        "manual": result.count("manual"),
        "rfqs": result.rfqs,
        "emails_sent": result.sent,
        "proposals": result.proposals,
        "notes": result.notes,
        "quotation_groups": result.quotation_groups,
    }
    if result.quotation_groups:
        groups = result.quotation_groups
        destinations = "; ".join(
            f"{g['category']}{' at ' + g['location'] if g['location'] else ''} → "
            f"{', '.join(g['suppliers']) or 'buyer to invite suppliers'}"
            for g in groups
        )
        split = (
            " because different categories or delivery locations need their own suppliers" if len(groups) > 1 else ""
        )
        response["next"] = {
            "message": f"{count(len(groups), 'quotation request')} created{split}. {destinations}. Review and send.",
            "documents": [{"no": no, "href": f"#/rfqs/{no}"} for no in result.rfqs],
            "href": f"#/rfqs/{result.rfqs[0]}",
        }
    return response
