"""A request for quotation for the lines of several approved requests at once (WP10, A11.7).

Lines of the same item, purchase unit, category and delivery place that are all heading for quotation are asked about
in one mail, so a supplier prices the same item once instead of three times and the buyer compares one set of offers.
Each line keeps its own request, quantity and need-by date; the RFQ has no request of its own (`request_no` is null)
and its type is 'combined'. This is the "consolidated at the quotation stage" case the consolidation engine leaves
alone: the saving here is the supplier's and the buyer's effort, not a price break (D-16 keeps a group of different
items out).

A line already waiting in a draft RFQ is taken out of it: nothing has gone to a supplier yet (D42), and an RFQ left
empty is cancelled with its sending proposal. A line whose RFQ has gone out is refused, as is a line bought another way
or already ordered. Nothing is sent here: like every RFQ, the combined one waits for a buyer's confirmation to send.
"""

from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal
from typing import Any

from sqlalchemy import text
from sqlalchemy.orm import Session

from p2p.formulas.buying_route import quotes_needed
from p2p.formulas.money import format_qty
from p2p.formulas.words import count
from p2p.platform import numbering, reference
from p2p.platform.sod import Actor
from p2p.sourcing import route, service


class CombinedError(Exception):
    def __init__(self, message: str, status: int = 422) -> None:
        super().__init__(message)
        self.status = status


@dataclass
class Created:
    rfq_no: str
    send_proposal_id: int | None
    invited: list[str]
    min_quotes: int
    note: str | None
    requests: list[str]
    lines: list[dict[str, Any]] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)


_LINE_SQL = """
    select rl.request_no, rl.line_no, rl.status as line_status, rl.qty, rl.uom,
           coalesce(rl.need_by, r.need_by) as need_by, coalesce(rl.est_price, i.standard_price) as est_price,
           rl.item_code, coalesce(i.name, rl.free_text) as name, i.active, i.capex,
           coalesce(i.purchase_uom, i.base_uom) as item_uom,
           coalesce(nullif(rl.category_code, ''), i.category_code) as category,
           coalesce(rl.delivery_location, r.ship_to_location) as location,
           r.status as request_status, r.priority,
           d.id as decision_id, d.method, d.rfq_no,
           (select q.status from rfq q where q.no = d.rfq_no) as rfq_status,
           exists (select 1 from po_line_source s where s.request_no = rl.request_no
                   and s.request_line_no = rl.line_no and s.status <> 'cancelled') as ordered
    from request_line rl
    join request r on r.no = rl.request_no
    left join item i on i.code = rl.item_code
    left join sourcing_decision d on d.request_no = rl.request_no and d.line_no = rl.line_no
    where rl.request_no = :n and rl.line_no = :l
"""


def _row(db: Session, request_no: str, line_no: int) -> dict[str, Any]:
    found = db.execute(text(_LINE_SQL), {"n": request_no, "l": line_no}).mappings().first()
    if found is None:
        raise CombinedError(f"line {line_no} of {request_no} does not exist", 404)
    row = dict(found)
    if row["ordered"]:
        raise CombinedError(f"line {line_no} of {request_no} is already on an order")
    if row["request_status"] != "approved":
        raise CombinedError(f"request {request_no} is {row['request_status']}: only approved lines are quoted")
    if row["line_status"] not in ("open", "sourcing"):
        raise CombinedError(f"line {line_no} of {request_no} is {row['line_status']}: it is not waiting to be sourced")
    if not row["item_code"]:
        raise CombinedError(f"line {line_no} of {request_no} has no item: it cannot join a combined RFQ")
    if row["active"] is False:
        raise CombinedError(f"line {line_no} of {request_no}: {row['item_code']} is not active")
    if row["capex"]:
        raise CombinedError(f"line {line_no} of {request_no}: {row['item_code']} is a capital item")
    if row["decision_id"] is not None and row["method"] != "rfq":
        raise CombinedError(f"line {line_no} of {request_no} is bought by {row['method']}, not quoted")
    if row["rfq_no"] and row["rfq_status"] != "draft":
        raise CombinedError(
            f"line {line_no} of {request_no}: {row['rfq_no']} has gone to the suppliers; award it or cancel it instead"
        )
    return row


def _group(rows: list[dict[str, Any]]) -> tuple[str, str | None, str, str | None]:
    """One combined RFQ is one group: the same item, purchase unit, category and delivery place."""
    first = rows[0]
    for row in rows[1:]:
        for key, what in (("item_code", "item"), ("item_uom", "purchase unit"), ("category", "category")):
            if row[key] != first[key]:
                raise CombinedError(f"one combined RFQ is for one {what}: {first[key]} and {row[key]} differ")
        if row["location"] != first["location"]:
            raise CombinedError(
                f"one combined RFQ is for one delivery place: {first['location']} and {row['location']} differ"
            )
    return str(first["item_code"]), first["item_uom"], str(first["category"] or ""), first["location"]


def checked(
    db: Session, request_lines: list[tuple[str, int]]
) -> tuple[list[dict[str, Any]], str, str | None, str, str | None]:
    """The lines (read and checked) of one combined RFQ and their item, purchase unit, category and place."""
    pairs = list(dict.fromkeys(request_lines))
    if len({no for no, _ in pairs}) < 2:
        raise CombinedError("a combined RFQ joins the lines of at least two requests")
    rows = [_row(db, no, line) for no, line in pairs]
    item, uom, category, location = _group(rows)
    if not category:
        raise CombinedError(f"{item} has no category: nobody can be found to quote it")
    return rows, item, uom, category, location


def blocker(db: Session, request_lines: list[tuple[str, int]]) -> str | None:
    """Why these lines cannot be quoted together, in words; None when one combined RFQ can take them."""
    try:
        checked(db, request_lines)
    except CombinedError as exc:
        return str(exc)
    return None


def create(
    db: Session,
    tenant: str,
    actor: Actor,
    *,
    request_lines: list[tuple[str, int]],
    as_of: date,
    note: str | None = None,
) -> Created:
    """Make one draft RFQ for these approved request lines and propose sending it to a buyer.

    Each line's decision points at the new RFQ; a line that waited in a draft RFQ is taken out of it. Nothing is written
    when any line cannot join.
    """
    del tenant  # the RFQ is in the session's company; kept in the signature like the other sourcing services
    db.execute(text("select pg_advisory_xact_lock(hashtext('sourcing'))"))
    rows, item, _uom, category, location = checked(db, request_lines)

    rule = route.rule_for(db, category, as_of)
    value = sum((Decimal(r["qty"]) * Decimal(r["est_price"] or 0) for r in rows), Decimal(0))
    outcomes = [
        service.LineOutcome(n, r["item_code"], str(r["name"] or r["item_code"]), Decimal(r["qty"]), r["uom"], "rfq", "")
        for n, r in enumerate(rows, start=1)
    ]
    for outcome in outcomes:
        outcome.min_quotes, outcome.route_rule = quotes_needed(value, rule), rule.version
    cat = db.execute(text("select min_quotes, buyer_user from item_category where code = :c"), {"c": category}).first()
    min_quotes, min_rule = service.quotation_count(
        db, category, cat[0] if cat else None, list(zip(rows, outcomes, strict=True))
    )
    wanted = max(int(service._app_setting(db, "rfq_supplier_count", "3")), min_quotes)
    suppliers, left_out = service.eligible_suppliers(db, category, [item], as_of, location)
    with_price = [s for s in suppliers if s.history]  # an active price record for the item: a price on file
    invited = (with_price if len(with_price) >= max(min_quotes, 1) else suppliers)[:wanted]
    requests = sorted({str(r["request_no"]) for r in rows})

    words: list[str] = []
    if len(invited) < min_quotes:
        words.append(
            f"Only {count(len(invited), 'supplier')} {'is' if len(invited) == 1 else 'are'} approved for {category}; "
            f"at least {min_quotes} quotes are wanted"
        )
    words.append(f"{count(len(requests), 'request')} quoted together: {', '.join(requests)}")
    if note and note.strip():
        words.append(note.strip())
    said = "; ".join(words)

    # take the lines out of their draft RFQs first, so an RFQ left empty is cancelled with its sending proposal
    for row in rows:
        if row["rfq_no"]:
            service._take_off_rfq(db, str(row["rfq_no"]), str(row["request_no"]), int(row["line_no"]), actor)

    rfq_no = numbering.next_number(db, "rfq", as_of)
    due = reference.calendar_for_location(db, location).add_working_days(
        as_of, int(service._org_setting(db, "default_rfq_response_days", "5"))
    )
    service.write_rfq(
        db, actor, no=rfq_no, buyer=cat[1] if cat else None, request_no=None, category=category, due=due,
        note=said, min_quotes=min_quotes, min_rule=min_rule, location=location,
        lines=[
            service.DraftLine(
                str(r["request_no"]), int(r["line_no"]), r["item_code"], r["name"], Decimal(r["qty"]), r["uom"],
                r["need_by"],
            )
            for r in rows
        ],
        suppliers=invited, rfq_type="combined", after={"kind": "combined", "requests": requests},
    )  # fmt: skip
    why = f"quotes asked from {len(invited)} suppliers in {rfq_no} with the lines of {', '.join(requests)}"
    for row in rows:
        if row["decision_id"] is None:
            db.execute(
                text(
                    "insert into sourcing_decision (request_no, line_no, method, uom, rfq_no, reason, route, "
                    "route_rule, checks, line_value, min_quotes, decided_on) values "
                    "(:n, :l, 'rfq', :u, :r, :why, 'rfq', :rule, '[]'::jsonb, :lv, :mq, :on)"
                ),
                {
                    "n": row["request_no"], "l": row["line_no"], "u": row["uom"], "r": rfq_no, "why": why,
                    "rule": rule.version, "lv": Decimal(row["qty"]) * Decimal(row["est_price"] or 0),
                    "mq": min_quotes, "on": as_of,
                },
            )  # fmt: skip
            db.execute(
                text("update request_line set status = 'sourcing' where request_no = :n and line_no = :l"),
                {"n": row["request_no"], "l": row["line_no"]},
            )
        else:
            db.execute(
                text(
                    "update sourcing_decision set rfq_no = :r, min_quotes = :mq, "
                    "reason = left(coalesce(reason, '') || '; ' || :why, 1000) where id = :i"
                ),
                {"r": rfq_no, "mq": min_quotes, "why": why, "i": row["decision_id"]},
            )
    db.commit()
    result = service.SourcingResult(rfq_no)
    service._dispatch(db, rfq_no, value, actor, result)
    return Created(
        rfq_no,
        result.proposals[0] if result.proposals else None,
        [s.code for s in invited],
        min_quotes,
        said,
        requests,
        [{"line_no": n, "request_no": r["request_no"], "qty": format_qty(r["qty"]), "need_by": r["need_by"]}
         for n, r in enumerate(rows, start=1)],
        left_out,
    )  # fmt: skip
