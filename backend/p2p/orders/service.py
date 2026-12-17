"""Purchase orders: one per supplier, made from the lines of an approved request that are ready to be bought.

A line is ready when it was sourced on a contract, bought directly by its buying route (once the purchase manager has
agreed, when that was needed), or a supplier was selected from its quotes. A line shared between suppliers becomes one
order line with each, for that supplier's part. The price is the contract price, the route's price on
file or last price, or the awarded net price, never an estimate; the GST rate is the item's (contract) or the quote's (award); the tax split
follows the supplier's state, the place of supply and the supplier's registration. A price well above the estimate
holds the order until a person accepts the variance (rule 5), then it goes for approval by the rule table.
"""

from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import text
from sqlalchemy.orm import Session

from p2p.approvals.workflow import org_code_of
from p2p.formulas.calendar import business_today
from p2p.formulas.contracts import ceiling_breach
from p2p.formulas.gst import Registration
from p2p.formulas.money import format_inr
from p2p.formulas.orders import (
    LineAmounts,
    charge_rate,
    current_gst_rate,
    line_amounts,
    order_totals,
    reverse_charge_marked,
    variance_pct,
)
from p2p.formulas.selection import delivery_date
from p2p.formulas.touchless import PRICE_LIST
from p2p.orders import contracts as contract_usage
from p2p.orders import versions, workflow
from p2p.platform import audit, numbering, proposals, reference
from p2p.platform.sod import Actor
from p2p.requests import structure

SERVICE = Actor("service", "ordering")
GST_HOLD = "No GST registration for "
GST_RESOLUTION = "po.resolve_gst_registration"


@dataclass(frozen=True)
class ReadySource:
    """One request line served by an order line, with the quantity and charge target it accounts for."""

    request_no: str
    request_line_no: int
    qty: Decimal
    need_by: date | None
    est_price: Decimal | None
    cost_centre_code: str | None
    gl_code: str | None
    source: str
    source_ref: str | None
    quote_no: str | None = None


@dataclass
class ReadyLine:
    request_no: str
    request_line_no: int
    item_code: str | None
    name: str
    qty: Decimal
    uom: str | None
    base_qty: Decimal | None
    est_price: Decimal | None
    need_by: date | None
    gl_code: str | None
    category: str | None
    location: str  # where the line is delivered: its own delivery location, else the request's
    supplier_code: str
    unit_price: Decimal
    gst_rate: Decimal
    source: str  # contract, direct (a buying route without quotes) or award
    source_ref: str  # the contract code (price_list when there is none), the route or the quote number
    quote_no: str | None = None
    price_record_id: int | None = None  # the contract price version a contract line was bought at
    delivery_date: date | None = None
    sources: tuple[ReadySource, ...] = ()
    consolidation_proposal_id: int | None = None
    buyer_user: int | None = None
    charges: tuple[tuple[str, Decimal], ...] = ()
    quote_charges: bool = True


def _contract_of(line: ReadyLine) -> str | None:
    """The contract a line is bought on; a price-list line has none."""
    return line.source_ref if line.source == "contract" and line.source_ref != PRICE_LIST else None


def _sources_of(line: ReadyLine) -> tuple[ReadySource, ...]:
    """The request lines an order line serves; an ordinary line serves exactly itself."""
    if line.sources:
        return line.sources
    return (
        ReadySource(
            line.request_no,
            line.request_line_no,
            line.qty,
            line.need_by,
            line.est_price,
            None,
            line.gl_code,
            line.source,
            line.source_ref,
            line.quote_no,
        ),
    )


@dataclass
class OrderResult:
    request_no: str
    pos: list[str] = field(default_factory=list)
    held: list[str] = field(default_factory=list)
    approved: list[str] = field(default_factory=list)  # POs approved on the spot (the rule says so)
    waiting: list[str] = field(default_factory=list)  # POs waiting for approvers
    skipped: list[str] = field(default_factory=list)  # why some lines could not be ordered yet


def _org_setting(db: Session, key: str, default: str) -> str:
    value = db.execute(text("select value from org_setting where key = :k"), {"k": key}).scalar()
    return str(value) if value else default


def ready_lines(db: Session, request_no: str, as_of: date) -> tuple[list[ReadyLine], list[str]]:
    """The lines of the request that can be ordered now, and a note for each that cannot yet."""
    rows = db.execute(
        text(
            "select rl.line_no, rl.item_code, coalesce(i.name, rl.free_text) as name, rl.qty, rl.uom, rl.base_qty, "
            "rl.est_price, rl.need_by, rl.gl_code, coalesce(nullif(rl.category_code, ''), i.category_code) as category, "
            "coalesce(rl.delivery_location, r.ship_to_location) as location, "
            "d.method, d.supplier_code as d_supplier, d.contract_code, d.price as d_price, d.rfq_no, d.route, d.price_record_id, "
            "(not d.needs_agreement or exists (select 1 from proposal p where p.id = d.proposal_id "
            "and p.status in ('approved', 'edited'))) as agreed, "
            "i.gst_rate_before, i.gst_rate_after, i.gst_rate_change_date, "
            "exists (select 1 from consolidation_line c where c.request_no = rl.request_no "
            "and c.request_line_no = rl.line_no and c.state = 'held') as held "
            "from request_line rl join request r on r.no = rl.request_no "
            "join sourcing_decision d on d.request_no = rl.request_no and d.line_no = rl.line_no "
            "left join item i on i.code = rl.item_code "
            "where rl.request_no = :n and rl.status = 'sourcing' and d.method in ('contract', 'direct', 'rfq') "
            "and (d.path_case is null or d.path_case <> 'waiting') "
            "and (d.method = 'rfq' or not exists (select 1 from po_line_source s where s.request_no = rl.request_no "
            "and s.request_line_no = rl.line_no and s.status <> 'cancelled')) order by rl.line_no"
        ),
        {"n": request_no},
    ).mappings()
    ready: list[ReadyLine] = []
    notes: list[str] = []
    lapsed = lapsed_contracts(db, request_no, as_of)
    for r in rows:
        if r["held"]:
            notes.append(f"line {r['line_no']} ({r['name']}): held while a consolidation proposal waits")
            continue
        common: dict[str, Any] = {
            "request_no": request_no,
            "request_line_no": r["line_no"],
            "item_code": r["item_code"],
            "name": r["name"],
            "qty": r["qty"],
            "uom": r["uom"],
            "base_qty": r["base_qty"],
            "est_price": r["est_price"],
            "need_by": r["need_by"],
            "gl_code": r["gl_code"],
            "category": r["category"],
            "location": r["location"],
        }
        if r["line_no"] in lapsed:
            notes.append(f"line {r['line_no']} ({r['name']}): {lapsed[r['line_no']]}, so it goes back to sourcing")
            continue
        if r["method"] in ("contract", "direct"):
            if not r["agreed"]:
                notes.append(f"line {r['line_no']} ({r['name']}): waiting for the approver to agree to the direct buy")
                continue
            rate = current_gst_rate(r["gst_rate_before"], r["gst_rate_after"], r["gst_rate_change_date"], as_of)
            if rate is None:
                notes.append(
                    f"line {r['line_no']} ({r['name']}): the item has no GST rate, so it cannot be ordered yet"
                )
                continue
            ready.append(
                ReadyLine(
                    **common,
                    supplier_code=r["d_supplier"],
                    unit_price=r["d_price"],
                    gst_rate=rate,
                    source=r["method"],
                    source_ref=(r["contract_code"] or PRICE_LIST) if r["method"] == "contract" else r["route"],
                    price_record_id=r["price_record_id"] if r["method"] == "contract" else None,
                )
            )
            continue
        # one row per supplier selected; a line shared between suppliers is ordered in parts, each from its own quote
        for award in db.execute(
            text(
                "select a.supplier_code, a.price, a.quote_no, ql.gst_rate, a.qty, a.split, a.conditional, "
                "a.lapsed_at, s.status, q.valid_until, q.received_on, ql.delivery_days from award a "
                "join quote q on q.no = a.quote_no join supplier s on s.code = a.supplier_code "
                "join rfq_line l on l.rfq_no = a.rfq_no and l.line_no = a.rfq_line_no "
                "join quote_line ql on ql.quote_no = a.quote_no and ql.rfq_line_no = a.rfq_line_no "
                "where a.rfq_no = :r and a.status = 'final' and l.request_no = :n and l.request_line_no = :l and not exists ("
                "select 1 from po_line_source s where s.request_no = :n and s.request_line_no = :l "
                "and s.source_ref = a.quote_no and s.status <> 'cancelled') order by a.qty desc, a.supplier_code"
            ),
            {"r": r["rfq_no"], "n": request_no, "l": r["line_no"]},
        ).mappings():
            supplier, quote_no, valid_until = award["supplier_code"], award["quote_no"], award["valid_until"]
            if award["lapsed_at"] is not None:
                notes.append(f"line {r['line_no']} ({r['name']}): the conditional award to {supplier} lapsed")
                continue
            if valid_until is not None and valid_until < as_of:  # DF-33: lapsed by order_request
                notes.append(
                    f"line {r['line_no']} ({r['name']}): {supplier}'s quote {quote_no} expired on {valid_until:%d %b %Y}"
                )
                continue
            if award["conditional"] and award["status"] != "active":
                notes.append(f"line {r['line_no']} ({r['name']}): waiting for the supplier's activation ({supplier})")
                continue
            share: dict[str, Any] = {}
            if award["split"]:  # the part's quantity, and the same share of the quantity in the base unit
                part = award["qty"]
                share = {
                    "qty": part,
                    "base_qty": r["base_qty"] * part / r["qty"] if r["base_qty"] is not None else None,
                }
            ready.append(
                ReadyLine(
                    **{**common, **share},
                    supplier_code=supplier,
                    unit_price=award["price"],
                    gst_rate=award["gst_rate"],
                    source="award",
                    source_ref=quote_no,
                    quote_no=quote_no,
                    delivery_date=delivery_date(award["received_on"], award["delivery_days"]),
                )
            )
    return ready, notes


def order_request(
    db: Session,
    tenant: str,
    request_no: str,
    actor: Actor = SERVICE,
    *,
    as_of: date,
    consolidate: bool = True,
    now: datetime | None = None,
) -> OrderResult:
    """Make a purchase order for each supplier of the request's ready lines.

    Unless `consolidate` is false (a released hold that must be ordered normally), approved lines are offered to the
    consolidation engine first. Its holds are then skipped by `ready_lines`."""
    from p2p.agents.autopilot_policy import policy_in_force
    from p2p.orders import autopilot_release

    if policy_in_force(db, as_of).po_mode != "local":
        return OrderResult(request_no)
    autopilot_release.lock_cases(db, autopilot_release.request_cases(db, [request_no]))
    db.execute(text("select pg_advisory_xact_lock(hashtext('ordering'))"))
    req = db.execute(text("select * from request where no = :n for update"), {"n": request_no}).mappings().first()
    result = OrderResult(request_no)
    if req is None:
        db.rollback()
        return result
    if consolidate and req["status"] == "approved":
        from p2p.sourcing import consolidation  # noqa: PLC0415 - sourcing builds on orders

        consolidation.suggest(db, as_of, actor=actor)
    expired = expired_awards(db, request_no, as_of)
    lapsed = lapsed_contracts(db, request_no, as_of)
    lines, notes = ready_lines(db, request_no, as_of)
    result.skipped.extend(notes)
    place(db, tenant, dict(req), lines, result, actor, as_of=as_of, now=now)
    for found in expired:
        lapse_expired(db, tenant, found)
    if lapsed:
        back_to_sourcing(db, tenant, request_no, lapsed)
    return result


def order_together(
    db: Session,
    tenant: str,
    request_lines: list[tuple[str, int]],
    actor: Actor,
    *,
    as_of: date,
    now: datetime | None = None,
) -> OrderResult:
    """One order per supplier (and set of terms, delivery place and tax treatment) for the chosen lines of several
    requests, whose route is already decided: the buyer's "Create one PO". The lines named are ordered; the rest of
    their requests is left alone."""
    from p2p.agents.autopilot_policy import policy_in_force
    from p2p.orders import autopilot_release

    nos = sorted({no for no, _ in request_lines})
    result = OrderResult(nos[0])
    if policy_in_force(db, as_of).po_mode != "local":
        result.skipped.append("purchase orders are made in the ERP, not here")
        return result
    autopilot_release.lock_cases(db, autopilot_release.request_cases(db, nos))
    db.execute(text("select pg_advisory_xact_lock(hashtext('ordering'))"))
    wanted = set(request_lines)
    lines: list[ReadyLine] = []
    for no in nos:
        ready, notes = ready_lines(db, no, as_of)
        lines += [line for line in ready if (line.request_no, line.request_line_no) in wanted]
        result.skipped.extend(notes)
    if lines:
        first = min(lines, key=lambda line: (line.need_by or date.max, line.request_no, line.request_line_no))
        req = dict(db.execute(text("select * from request where no = :n"), {"n": first.request_no}).mappings().one())
        place(db, tenant, req, lines, result, actor, as_of=as_of, now=now)
    return result


def lapsed_contracts(db: Session, request_no: str, as_of: date) -> dict[int, str]:
    """Contract lines not yet ordered whose price record or contract is no longer in force on the date (it expired,
    was withdrawn or replaced after the line was sourced), each with the reason in words. The old price is never used."""
    return {
        int(
            r[0]
        ): f"the contract price it was sourced at ({r[1] or PRICE_LIST}) is no longer in force on {as_of:%d %b %Y}"
        for r in db.execute(
            text(
                "select d.line_no, d.contract_code from sourcing_decision d "
                "join request_line rl on rl.request_no = d.request_no and rl.line_no = d.line_no "
                "left join price_record pr on pr.id = d.price_record_id "
                "left join contract c on c.code = coalesce(pr.contract_code, d.contract_code) "
                "where d.request_no = :n and d.method = 'contract' and rl.status = 'sourcing' and not ("
                "(d.price_record_id is null or (pr.status = 'active' and pr.valid_from <= :d "
                "and (pr.valid_to is null or pr.valid_to >= :d))) and (coalesce(pr.contract_code, d.contract_code) is null "
                "or (c.status = 'active' and c.valid_from <= :d and (c.valid_to is null or c.valid_to >= :d)))) "
                "and not exists (select 1 from po_line_source s where s.request_no = d.request_no "
                "and s.request_line_no = d.line_no and s.status <> 'cancelled') order by d.line_no"
            ),
            {"n": request_no, "d": as_of},
        )
    }


def back_to_sourcing(db: Session, tenant: str, request_no: str, lapsed: dict[int, str]) -> None:
    """Contract lines whose price lapsed before their order go back to be sourced again, the way any approved line is:
    the line is open, its old decision is gone, and the sourcing job decides it afresh on today's prices."""
    from p2p.platform import worker  # noqa: PLC0415 - the worker loads every job module

    for line_no, why in lapsed.items():
        old = db.execute(
            text(
                "delete from sourcing_decision where request_no = :n and line_no = :l and method = 'contract' "
                "returning supplier_code, contract_code, price, price_record_id"
            ),
            {"n": request_no, "l": line_no},
        ).first()
        if old is None:
            continue
        db.execute(
            text("update request_line set status = 'open' where request_no = :n and line_no = :l"),
            {"n": request_no, "l": line_no},
        )
        audit.record(
            db, SERVICE, "sourcing.route_back", "request", f"{request_no}/{line_no}",
            before={"method": "contract", "supplier": old[0], "contract": old[1], "price": str(old[2]),
                    "price_record": old[3]},
            after={"status": "open"}, reason=f"{why}; it is sourced again",
        )  # fmt: skip
    db.commit()
    worker.enqueue(tenant, "source_request", {"request_no": request_no})


EXPIRED_TASK = "quote_expired"
EXPIRED_SLA_HOURS = 18  # two working days


def expired_awards(db: Session, request_no: str, as_of: date) -> list[dict[str, Any]]:
    """Final awards of the request not yet ordered whose quote's validity ended before the date (DF-33). A quote
    with no validity date stays valid (OP-11)."""
    return [
        dict(r)
        for r in db.execute(
            text(
                "select a.id, a.rfq_no, a.rfq_line_no, a.supplier_code, a.quote_no, q.valid_until, "
                "coalesce(s.trade_name, s.legal_name) as supplier_name from award a "
                "join quote q on q.no = a.quote_no join supplier s on s.code = a.supplier_code "
                "join rfq_line l on l.rfq_no = a.rfq_no and l.line_no = a.rfq_line_no "
                "where l.request_no = :n and a.status = 'final' and a.lapsed_at is null and q.valid_until < :d "
                "and not exists (select 1 from po_line_source s where s.source_ref = a.quote_no and s.request_no = :n "
                "and s.request_line_no = l.request_line_no and s.status <> 'cancelled') order by a.rfq_no, a.rfq_line_no"
            ),
            {"n": request_no, "d": as_of},
        ).mappings()
    ]


def lapse_expired(db: Session, tenant: str, a: dict[str, Any]) -> None:
    """An award whose quote expired before its order lapses: the RFQ is out again and its buyer decides (renew the
    price, or select another valid quote with a reason). Nothing is awarded to anyone else (OP-10)."""
    from p2p.platform import tasks  # noqa: PLC0415 - tasks import the notification layer
    from p2p.sourcing import closing  # noqa: PLC0415 - sourcing builds on orders

    why = (
        f"{a['supplier_name']}'s quote {a['quote_no']} expired on {a['valid_until']:%d %b %Y} before the order was made"
    )
    done = db.execute(
        text("update award set lapsed_at = now(), lapse_reason = :w where id = :i and lapsed_at is null returning id"),
        {"w": why, "i": a["id"]},
    ).first()
    if done is None:
        db.rollback()
        return
    db.execute(text("update rfq set status = 'sent' where no = :n and status = 'awarded'"), {"n": a["rfq_no"]})
    audit.record(
        db, SERVICE, "award.lapsed", "rfq", a["rfq_no"],
        after={"line": a["rfq_line_no"], "supplier": a["supplier_code"], "quote": a["quote_no"]}, reason=why,
    )  # fmt: skip
    db.commit()
    tasks.create_task(
        db, tenant, kind=EXPIRED_TASK,
        title=f"{a['rfq_no']} line {a['rfq_line_no']}: {a['supplier_name']}'s quote expired before the order was made",
        assignee=closing.buyer_of(db, tenant, a["rfq_no"]), sla_hours=EXPIRED_SLA_HOURS,
        payload={
            "rfq_no": a["rfq_no"], "line": a["rfq_line_no"], "supplier": a["supplier_code"], "quote": a["quote_no"],
            "why": why, "link": f"#/rfqs/{a['rfq_no']}",
            "next": "Ask for a renewed price (a revision; extend the closing date first if the RFQ has closed) or "
            "select another valid quote with a reason; nothing was awarded automatically",
        },
        actor=SERVICE, email=False,
    )  # fmt: skip


def place(
    db: Session,
    tenant: str,
    req: dict[str, Any],
    lines: list[ReadyLine],
    result: OrderResult,
    actor: Actor,
    *,
    as_of: date,
    now: datetime | None = None,
) -> None:
    """Make the orders for lines that are ready and send each for approval (or approve it, when the rule says so). Also
    used for the order a buyer raises after goods came without one (receiving/unordered.py)."""
    # Separate reverse-charge and regular lines because the tax treatment is stored on the order header.
    suppliers: dict[str, tuple[str | None, str | None]] = {}
    by_group: dict[tuple[str, str | None, str | None, str, bool], list[ReadyLine]] = {}
    for line in lines:
        if line.supplier_code not in suppliers:
            terms, flag = db.execute(
                text("select payment_terms_code, reverse_charge from supplier where code = :c"),
                {"c": line.supplier_code},
            ).one()
            suppliers[line.supplier_code] = terms, flag
        terms, flag = suppliers[line.supplier_code]
        payment, delivery = _terms(db, [line], _contract_of(line), terms)
        reverse_charge = _line_reverse_charge(db, line, flag, as_of)
        by_group.setdefault((line.supplier_code, payment, delivery, line.location, reverse_charge), []).append(line)
    created: list[tuple[str, bool]] = []
    for key, group in sorted(by_group.items(), key=lambda kv: tuple(str(x or "") for x in kv[0])):
        supplier, payment, delivery, location, reverse_charge = key
        charge_quotes = _quoted_charges(group)
        if reverse_charge:
            # A quote spanning both orders charges freight and packing once, on the regular order.
            charge_quotes -= _quoted_charges(by_group.get((supplier, payment, delivery, location, False), []))
        outcome = _create_po(
            db, tenant, req, supplier, group, as_of, actor, result,
            reverse_charge=reverse_charge, charge_quotes=charge_quotes,
        )  # fmt: skip
        if outcome:
            created.append(outcome)
    from p2p.agents.autopilot_policy import policy_in_force
    from p2p.formulas.calendar import business_now
    from p2p.orders import autopilot_release

    policy = policy_in_force(db, as_of)
    releases = {}
    if policy.enabled and policy.po_mode == "local" and not policy.trial_mode:
        for po_no, held in created:
            if not held:
                version = int(db.execute(text("select version from po where no = :n"), {"n": po_no}).scalar_one())
                releases[po_no] = autopilot_release.prepare_release(
                    db, tenant, po_no, version, now=now or business_now()
                )
    db.commit()
    for po_no, held in created:
        if held:
            continue
        if po_no in releases and releases[po_no].state in {"held", "stopped"}:
            result.held.append(po_no)
            continue
        status = workflow.submit(db, tenant, po_no, actor, today=as_of)
        (result.approved if status == "approved" else result.held if status == "held" else result.waiting).append(po_no)


def _line_reverse_charge(db: Session, line: ReadyLine, supplier_flag: str | None, as_of: date) -> bool:
    if reverse_charge_marked(supplier_flag):
        return True
    category_flag, item_flag, hsn, kind = db.execute(
        text(
            "select c.reverse_charge_default, i.gst_reverse_charge, i.hsn_sac, coalesce(nullif(i.kind, ''), c.kind) "
            "from (values (cast(:item as text), cast(:category as text))) as l(item_code, category_code) "
            "left join item i on i.code = l.item_code "
            "left join item_category c on c.code = coalesce(nullif(l.category_code, ''), i.category_code)"
        ),
        {"category": line.category, "item": line.item_code},
    ).one()
    if reverse_charge_marked(category_flag, item_flag):
        return True
    rate = reference.gst_rate_for(
        db, hsn, as_of, "services" if kind == "service" else "goods", description=line.name
    ) if hsn else None  # fmt: skip
    return bool(rate and rate.reverse_charge and not rate.needs_review and rate.igst == line.gst_rate)


def _quoted_charges(lines: list[ReadyLine]) -> set[str]:
    return {ln.quote_no for ln in lines if ln.quote_no} if any(ln.quote_charges for ln in lines) else set()


def _create_po(
    db: Session,
    tenant: str,
    req: dict[str, Any],
    supplier_code: str,
    lines: list[ReadyLine],
    as_of: date,
    actor: Actor,
    result: OrderResult,
    *,
    reverse_charge: bool | None = None,
    charge_quotes: set[str] | None = None,
) -> tuple[str, bool] | None:
    sup = (
        db.execute(
            text(
                "select gstin, state_code, gst_reg_type, payment_terms_code, reverse_charge from supplier where code = :c"
            ),
            {"c": supplier_code},
        )
        .mappings()
        .one()
    )
    ship_to = lines[0].location  # every line of the group goes to the same place
    buyer_gstin, supply_state = place_of_supply(db, ship_to)
    supplier_state = sup["state_code"] or (str(sup["gstin"])[:2] if sup["gstin"] else None)
    if not supplier_state or not supply_state:
        result.skipped.append(
            f"{supplier_code}: the state of the supplier or of the delivery place is unknown, so the GST cannot be split"
        )
        return None
    registration = Registration(sup["gst_reg_type"] or "regular")
    all_sources = [source for line in lines for source in _sources_of(line)]
    leading = min(all_sources, key=lambda s: (s.need_by or date.max, s.request_no, s.request_line_no))
    request_no = leading.request_no
    proposal_id = next((line.consolidation_proposal_id for line in lines if line.consolidation_proposal_id), None)

    if reverse_charge is None:  # consolidation passes deliveries of one item/category
        reverse_charge = _line_reverse_charge(db, lines[0], sup["reverse_charge"], as_of)
    amounts = [
        line_amounts(
            ln.qty,
            ln.unit_price,
            ln.gst_rate,
            supplier_state,
            supply_state,
            registration,
            reverse_charge=reverse_charge,
        )  # fmt: skip
        for ln in lines
    ]
    charges = [charge for line in lines for charge in line.charges if charge[1] > 0]
    for quote_no in sorted(_quoted_charges(lines) if charge_quotes is None else charge_quotes):
        freight, packing, insurance, one_off = db.execute(
            text("select freight, packing_forwarding, insurance, one_off_charge from quote where no = :n"),
            {"n": quote_no},
        ).one()
        charges.extend(
            (kind, amt)
            for kind, amt in (
                ("freight", freight), ("packing_forwarding", packing), ("insurance", insurance), ("one_off", one_off),
            )
            if amt and amt > 0
        )  # fmt: skip
    rate = charge_rate([ln.gst_rate for ln in lines])
    charge_parts: list[tuple[str, Decimal, LineAmounts]] = [
        (
            kind,
            amt,
            line_amounts(1, amt, rate, supplier_state, supply_state, registration, reverse_charge=reverse_charge),
        )
        for kind, amt in charges
    ]
    totals = order_totals([*amounts, *(part for _, _, part in charge_parts)])

    contracts = {code for ln in lines if (code := _contract_of(ln))}
    contract_code = next(iter(contracts)) if len(contracts) == 1 and all(_contract_of(ln) for ln in lines) else None
    terms = _terms(db, lines, contract_code, sup["payment_terms_code"])
    rfqs = {
        r[0]
        for source in all_sources
        if source.quote_no
        for r in db.execute(text("select rfq_no from quote where no = :n"), {"n": source.quote_no})
    }
    buyer = (
        lines[0].buyer_user
        or db.execute(text("select buyer_user from item_category where code = :c"), {"c": lines[0].category}).scalar()
    )
    po_no = numbering.next_number(db, "po", as_of, location_code=ship_to)

    band = Decimal(_org_setting(db, "price_band_pct", "15"))
    over: list[str] = []
    for line in lines:
        for source in _sources_of(line):
            v = variance_pct(line.unit_price, source.est_price) if source.est_price else None
            if v is not None and v > band:
                over.append(
                    f"{line.name}: {format_inr(line.unit_price)} is {v}% above the estimate {format_inr(source.est_price)}"
                )
    holds = ["Price above the estimate by more than " + f"{band}%: " + "; ".join(over)] if over else []
    for code in sorted(c for c in contracts if c):
        use = contract_usage.usage(db, code)
        new = sum((a.taxable for ln, a in zip(lines, amounts, strict=True) if ln.source_ref == code), Decimal(0))
        breach = ceiling_breach(use.max_value, use.used, new)
        if breach > 0 and use.max_value is not None:
            holds.append(
                f"Contract {code} would go over its ceiling of {format_inr(use.max_value)} by {format_inr(breach)} "
                f"({format_inr(use.used)} already ordered)"
            )
    gst_hold = _missing_gst_registration(db, supply_state) if not buyer_gstin else None
    hold = "\n".join(filter(None, (gst_hold, "; ".join(holds)))) or None

    db.execute(
        text(
            "insert into po (no, po_type, supplier_code, supplier_gstin, buyer_gstin, ship_to_location, buyer, request_no, "
            "rfq_no, contract_code, payment_terms_code, delivery_terms, taxable, cgst, sgst, igst, total, status, hold_reason, "
            "consolidation_proposal_id, reverse_charge) values (:no, :type, :sup, :sg, :bg, :loc, :buyer, :req, :rfq, "
            ":cc, :pt, :dt, :tx, :cg, :sg2, :ig, :tot, 'draft', :hold, :proposal, :rc)"
        ),
        {
            "no": po_no,
            "type": "contract_release" if contract_code else "standard",
            "sup": supplier_code,
            "sg": sup["gstin"],
            "bg": buyer_gstin,
            "loc": ship_to,
            "buyer": str(buyer) if buyer is not None else None,
            "req": request_no,
            "rfq": next(iter(rfqs)) if len(rfqs) == 1 else None,
            "cc": contract_code,
            "pt": terms[0],
            "dt": terms[1],
            "tx": totals.taxable,
            "cg": totals.cgst,
            "sg2": totals.sgst,
            "ig": totals.igst,
            "tot": totals.total,
            "hold": hold,
            "proposal": proposal_id,
            "rc": reverse_charge,
        },
    )
    for n, (ln, amt) in enumerate(zip(lines, amounts, strict=True), start=1):
        sources = _sources_of(ln)
        only = sources[0] if len(sources) == 1 else None
        kinds = {source.source for source in sources}
        refs = {source.source_ref for source in sources}
        line_source = next(iter(kinds)) if len(kinds) == 1 else "direct"
        line_ref = next(iter(refs)) if len(refs) == 1 else None
        db.execute(
            text(
                "insert into po_line (po_no, line_no, request_no, request_line_no, item_code, description, qty, uom, base_qty, "
                "unit_price, est_price, gst_rate, taxable, cgst, sgst, igst, need_by, gl_code, source, source_ref, price_record_id) "
                "values (:po, :n, :req, :rl, :item, :d, :q, :u, :bq, :p, :est, :g, :tx, :cg, :sg, :ig, :need, :gl, :src, :ref, :prid)"
            ),
            {
                "po": po_no,
                "n": n,
                "req": only.request_no if only else None,
                "rl": only.request_line_no if only else None,
                "item": ln.item_code,
                "d": ln.name,
                "q": ln.qty,
                "u": ln.uom,
                "bq": ln.base_qty,
                "p": ln.unit_price,
                "est": only.est_price if only else ln.est_price,
                "g": ln.gst_rate,
                "tx": amt.taxable,
                "cg": amt.cgst,
                "sg": amt.sgst,
                "ig": amt.igst,
                "need": ln.delivery_date or ln.need_by,
                "gl": (only.gl_code if only else None) or ln.gl_code,
                "src": line_source,
                "ref": line_ref,
                "prid": ln.price_record_id,
            },
        )
        allocation_seq = 1
        for source in sources:
            db.execute(
                text(
                    "insert into po_line_source (po_no, po_line_no, request_no, request_line_no, qty, need_by, "
                    "cost_centre_code, gl_code, source_ref) values (:po, :n, :r, :l, :q, :need, "
                    "coalesce(cast(:cc as text), (select r.cost_centre_code from request_line r where r.request_no = :r and r.line_no = :l)), "
                    "coalesce(cast(:gl as text), (select coalesce(r.gl_code, p.gl_code) from request_line r "
                    "left join po_line p on p.po_no = :po and p.line_no = :n "
                    "where r.request_no = :r and r.line_no = :l)), :ref)"
                ),
                {
                    "po": po_no,
                    "n": n,
                    "r": source.request_no,
                    "l": source.request_line_no,
                    "q": source.qty,
                    "need": source.need_by,
                    "cc": source.cost_centre_code,
                    "gl": source.gl_code,
                    "ref": source.source_ref,
                },
            )
            db.execute(
                text("update request_line set status = 'ordered' where request_no = :n and line_no = :l"),
                {"n": source.request_no, "l": source.request_line_no},
            )
            carried = structure.carry_to_po(
                db,
                po_no,
                n,
                source.request_no,
                source.request_line_no,
                source.qty,
                ln.unit_price,
                start_seq=allocation_seq,
            )
            allocation_seq += carried
    for kind, amount, amt in charge_parts:
        db.execute(
            text(
                "insert into po_charge (po_no, type, amount, gst_rate, cgst, sgst, igst) values (:po, :t, :a, :g, :cg, :sg, :ig)"
            ),
            {"po": po_no, "t": kind, "a": amount, "g": rate, "cg": amt.cgst, "sg": amt.sgst, "ig": amt.igst},
        )
    # the request closes itself when its last line is ordered (the trigger on request_line keeps that in step)
    versions.record(db, po_no, made_by=versions.made_by(actor))
    audit.record(
        db,
        actor,
        "po.create",
        "po",
        po_no,
        after={
            "request": request_no,
            "supplier": supplier_code,
            "lines": len(lines),
            "sources": len(all_sources),
            "consolidation_proposal": proposal_id,
            "taxable": totals.taxable,
            "tax": totals.cgst + totals.sgst + totals.igst,
            "total": totals.total,
            "place_of_supply": supply_state,
            "supplier_state": supplier_state,
            "buyer_gstin": buyer_gstin,
            "reverse_charge": reverse_charge,
            "buyer_gst": totals.buyer_gst,
            "held": bool(hold),
        },
    )
    result.pos.append(po_no)
    if hold:
        _propose_hold_resolution(db, tenant, po_no, hold)
        result.held.append(po_no)
        return po_no, True
    return po_no, False


def place_of_supply(db: Session, location: str) -> tuple[str | None, str | None]:
    """The buyer's GSTIN in the delivery state, and the delivery state itself."""
    loc = db.execute(text("select gstin, state_code from location where code = :c"), {"c": location}).first()
    if loc is None or not loc.state_code:
        return None, None
    state = str(loc.state_code)
    gstin = loc.gstin
    if gstin and gstin[:2] == state:
        return str(gstin), state
    gstin = db.execute(
        text(
            "select gstin from gst_registration where state_code = :s and left(gstin, 2) = :s "
            "order by is_default desc nulls last, gstin limit 1"
        ),
        {"s": state},
    ).scalar()
    return gstin, state


def _missing_gst_registration(db: Session, state: str) -> str:
    name = db.execute(text("select name from ref_gst_state where code = :s"), {"s": state}).scalar()
    return f"{GST_HOLD}{name or 'state ' + state}: add one or choose the GSTIN to bill"


def _propose_hold_resolution(db: Session, tenant: str, po_no: str, hold: str) -> None:
    registration_hold = hold.startswith(GST_HOLD)
    if registration_hold:
        summary = f"Confirm the billing GSTIN for {po_no} after updating its delivery location or GST registration"
    elif "ceiling" in hold:
        summary = f"Accept {po_no} despite: {hold}"
    else:
        summary = f"Accept a price above the estimate on {po_no}: {hold}"
    pid = proposals.propose(
        db,
        SERVICE,
        action=GST_RESOLUTION if registration_hold else "po.accept_variance",
        summary=summary,
        payload={"po_no": po_no, "tenant": tenant},
        required_permission="po.approve",
        risk="medium",
        commit=False,
    )
    db.execute(text("update po set hold_proposal_id = :p where no = :n"), {"p": pid, "n": po_no})


def _gst_resolution(db: Session, po_no: str, *, lock: bool = False) -> tuple[str, str, int]:
    query = "select status, ship_to_location, hold_reason, version, hold_proposal_id from po where no = :n"
    po = db.execute(text(query + (" for update" if lock else "")), {"n": po_no}).first()
    running = proposals.RUNNING.get()
    if (
        po is None
        or po.status != "draft"
        or not (po.hold_reason or "").startswith(GST_HOLD)
        or (running and po.hold_proposal_id != running[0])
    ):
        raise proposals.StaleError(f"{po_no} is no longer waiting for this GST registration decision")
    gstin, _ = place_of_supply(db, po.ship_to_location)
    reason, _, other_hold = po.hold_reason.partition("\n")
    if not gstin:
        raise proposals.StaleError(reason)
    return gstin, other_hold, int(po.version)


@proposals.guard(GST_RESOLUTION)
def _check_gst_resolution(db: Session, payload: dict[str, Any], actor: Actor) -> None:
    _gst_resolution(db, str(payload["po_no"]))


@proposals.executor(GST_RESOLUTION)
def _resolve_gst_registration(db: Session, payload: dict[str, Any], actor: Actor) -> dict[str, Any]:
    po_no, tenant = str(payload["po_no"]), str(payload["tenant"])
    gstin, other_hold, version = _gst_resolution(db, po_no, lock=True)
    db.execute(
        text("update po set buyer_gstin = :g, hold_reason = :h, hold_proposal_id = null, version = :v where no = :n"),
        {"g": gstin, "h": other_hold or None, "v": version + 1, "n": po_no},
    )
    versions.record(db, po_no, made_by=versions.made_by(actor), reason="Billing GSTIN confirmed")
    audit.record(db, actor, "po.gst_registration_confirmed", "po", po_no, after={"buyer_gstin": gstin})
    if other_hold:
        _propose_hold_resolution(db, tenant, po_no, other_hold)
        return {"status": "held"}
    db.commit()
    return {"status": workflow.submit(db, tenant, po_no, SERVICE, today=business_today())}


def _terms(
    db: Session, lines: list[ReadyLine], contract_code: str | None, supplier_terms: str | None
) -> tuple[str | None, str | None]:
    """Payment and delivery terms: the contract's, else the quote's, else the supplier's own."""
    if contract_code:
        row = db.execute(
            text("select payment_terms_code, delivery_terms from contract where code = :c"), {"c": contract_code}
        ).first()
        if row:
            return row[0] or supplier_terms, row[1]
    for ln in lines:
        if ln.quote_no:
            row = db.execute(
                text("select payment_terms_code, delivery_terms from quote where no = :n"), {"n": ln.quote_no}
            ).first()
            if row and (row[0] or row[1]):
                return row[0] or supplier_terms, row[1]
    return supplier_terms, None


@proposals.guard("po.accept_variance")
def _may_accept_variance(db: Session, payload: dict[str, Any], actor: Actor) -> None:
    """Accepting the price is an approval: its band's people only, never the order's makers."""
    if actor.kind == "user":
        po = db.execute(text("select * from po where no = :n"), {"n": str(payload["po_no"])}).mappings().one()
        if (po["hold_reason"] or "").startswith(GST_HOLD):
            raise proposals.StaleError(po["hold_reason"].partition("\n")[0])
        workflow.refuse_outside_band(db, dict(po), org_code_of(db, int(actor.id)))


@proposals.executor("po.accept_variance")
def _accept_variance(db: Session, payload: dict[str, Any], actor: Actor) -> dict[str, Any]:
    """A person accepted the price above the estimate: the hold is lifted and the order goes for approval."""
    po_no, tenant = str(payload["po_no"]), str(payload["tenant"])
    _may_accept_variance(db, payload, actor)
    held = db.execute(text("select hold_reason from po where no = :n and status = 'draft'"), {"n": po_no}).scalar()
    db.execute(
        text(
            "update po set hold_reason = null, hold_proposal_id = null, "
            "budget_accepted = budget_accepted or :b where no = :n and status = 'draft'"
        ),
        {"n": po_no, "b": str(held or "").startswith("Over budget")},
    )
    audit.record(db, actor, "po.variance_accepted", "po", po_no)
    db.commit()

    # the system sends the order on for approval: accepting its price does not make this person one of its makers
    return {"status": workflow.submit(db, tenant, po_no, SERVICE, today=business_today())}


def sweep(db: Session, tenant: str, *, as_of: date, actor: Actor = SERVICE) -> list[OrderResult]:
    """Order every request that has lines ready to buy (a retry, and the safety net for jobs that were lost)."""
    numbers = [
        r[0]
        for r in db.execute(
            text(
                "select distinct rl.request_no from request_line rl where rl.status = 'sourcing' "
                "and not exists (select 1 from po_line_source s where s.request_no = rl.request_no "
                "and s.request_line_no = rl.line_no and s.status <> 'cancelled') "
                "and not exists (select 1 from consolidation_line c where c.request_no = rl.request_no "
                "and c.request_line_no = rl.line_no and c.state = 'held') order by 1"
            )
        )
    ]
    results = [order_request(db, tenant, no, actor, as_of=as_of) for no in numbers]
    return [r for r in results if r.pos or r.skipped]
