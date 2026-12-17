"""What is actually spent against a budget (`budget_actual`), the one place it is written (task 3.7, D-10).

A stocked item is spent when its goods are accepted at receipt (at once, or when inspection accepts them), at the order
price; a rejected quantity is never spent. Everything else (services, goods not kept in stock, free-text lines) is spent
when its invoice is paid, at the invoice's taxable value, in the month the invoice was received; freight and packing on
an invoice are spent then too, less a discount taken. A price difference on a stocked line's invoice is not posted here
(that is purchase price variance, task 13.2).

Each row is booked in the month the event happened unless that month is locked; then in the first open month after it,
keeping the event's month (`event_period`), with an audit row `budget.actual_moved`. A receipt reversal (task 3.6) will
post a negative amount through `post_receipt`.
"""

from datetime import date
from decimal import Decimal
from typing import Any

from sqlalchemy import text
from sqlalchemy.orm import Session

from p2p.formulas.allocations import split_value
from p2p.formulas.budget import post_period, receipt_actual, receipt_reversal_actual
from p2p.formulas.sources import Share
from p2p.platform import audit
from p2p.platform.sod import Actor

D = Decimal
ZERO = Decimal(0)


def locked_periods(db: Session) -> set[str]:
    return {str(r[0]) for r in db.execute(text("select period from budget_period_lock"))}


def _month(d: date) -> str:
    return f"{d.year}-{d.month:02d}"


def _insert(db: Session, actor: Actor, row: dict[str, Any], current: str, locked: set[str]) -> dict[str, Any]:
    """Write one row in the month it may be booked in; say so in the audit log when it was moved."""
    row = {**row, "period": post_period(row["event_period"], locked, current)}
    new_id = db.execute(
        text(
            "insert into budget_actual (invoice_no, source, gr_no, po_no, po_line_no, request_no, request_line_no, "
            "cost_centre_code, gl_code, location_code, period, event_period, amount, allocation_seq) values "
            "(:invoice_no, :source, :gr_no, :po_no, :po_line_no, :request_no, :request_line_no, :cost_centre_code, "
            ":gl_code, :location_code, :period, :event_period, :amount, :allocation_seq) returning id"
        ),
        row,
    ).scalar_one()
    if row["period"] != row["event_period"]:
        audit.record(
            db, actor, "budget.actual_moved", "budget_actual", new_id,
            before={"period": row["event_period"]}, after={"period": row["period"]},
            reason=f"{row['event_period']} is locked",
        )  # fmt: skip
    return {**row, "id": new_id, "amount": str(row["amount"])}


def _line(db: Session, po_no: str, line_no: int) -> dict[str, Any] | None:
    found = (
        db.execute(
            text(
                "select pl.po_no, pl.line_no, pl.unit_price, pl.item_code, pl.request_no, pl.request_line_no, "
                "coalesce(rl.gl_code, pl.gl_code) as gl_code, rl.cost_centre_code, p.ship_to_location, "
                "coalesce(i.stocked, false) as stocked from po_line pl join po p on p.no = pl.po_no "
                "left join request_line rl on rl.request_no = pl.request_no and rl.line_no = pl.request_line_no "
                "left join item i on i.code = pl.item_code where pl.po_no = :p and pl.line_no = :l"
            ),
            {"p": po_no, "l": line_no},
        )
        .mappings()
        .first()
    )
    return dict(found) if found else None


Pot = tuple[str | None, int | None, str | None, str | None, int | None, Decimal]
# (request_no, request_line_no, cost centre, GL account, allocation seq, amount)


def _source_parts(db: Session, ln: dict[str, Any], shares: list[Share]) -> list[list[dict[str, Any]]] | None:
    """Each source's own allocation parts, for the shares given.

    The parts were carried source by source, in the order the order line's sources are read (earliest need first), one
    row for each part of that request line's split (`pr_line_allocation`, which A9 keeps as the order was placed). All
    the line's sources are walked, cancelled ones included, because their parts were carried too; a share only takes
    what belongs to its own request line. Where the counts no longer add up to the rows on the order line, the split
    cannot be trusted and None is returned, so each source is charged where its own request line says."""
    rows = [
        dict(r)
        for r in db.execute(
            text(
                "select seq, cost_centre_code, gl_code, amount from po_line_allocation "
                "where po_no = :p and line_no = :l order by seq"
            ),
            {"p": ln["po_no"], "l": ln["line_no"]},
        ).mappings()
    ]
    carried: dict[tuple[str, int], list[dict[str, Any]]] = {}
    at = 0
    for source in db.execute(
        text(
            "select request_no, request_line_no from po_line_source where po_no = :p and po_line_no = :l "
            "order by coalesce(need_by, 'infinity'::date), request_no, request_line_no"
        ),
        {"p": ln["po_no"], "l": ln["line_no"]},
    ).all():
        key = (str(source[0]), int(source[1]))
        count = int(
            db.execute(
                text("select count(*) from pr_line_allocation where request_no = :r and line_no = :l"),
                {"r": key[0], "l": key[1]},
            ).scalar_one()
        )
        carried[key] = rows[at : at + count]
        at += count
    if at != len(rows):
        return None
    return [carried.get((share.request_no, share.line_no), []) for share in shares]


def _pots(db: Session, ln: dict[str, Any], amount: Decimal, shares: list[Share] | None = None) -> list[Pot]:
    """How an order line's spend is put on the books: one pot for each of its allocations, or one for the line.

    The parts come from the order line's own copy (`po_line_allocation`), which was made when the order was placed, so
    a request changed later cannot move money that is already spent. A consolidated line is charged once for each
    request line it serves (`shares`), and each of those is split again by that source's own allocation parts."""
    if not shares:
        return [
            (ln["request_no"], ln["request_line_no"], cost_centre, gl_code, seq, part)
            for cost_centre, gl_code, seq, part in _line_pots(db, ln, amount)
        ]
    out: list[Pot] = []
    weights = [share.qty for share in shares]
    by_source = _source_parts(db, ln, shares)
    for index, (share, part_amount) in enumerate(zip(shares, split_value(weights, amount), strict=True)):
        parts = by_source[index] if by_source is not None else []
        if not parts:
            out.append(
                (
                    share.request_no,
                    share.line_no,
                    share.cost_centre_code or ln["cost_centre_code"],
                    share.gl_code or ln["gl_code"],
                    None,
                    part_amount,
                )
            )
            continue
        for p, sub in zip(parts, split_value([D(p["amount"]) for p in parts], part_amount), strict=True):  # fmt: skip
            out.append(
                (
                    share.request_no,
                    share.line_no,
                    p["cost_centre_code"] or share.cost_centre_code or ln["cost_centre_code"],
                    p["gl_code"] or share.gl_code or ln["gl_code"],
                    int(p["seq"]),
                    sub,
                )
            )
    return out


def _line_pots(
    db: Session, ln: dict[str, Any], amount: Decimal
) -> list[tuple[str | None, str | None, int | None, Decimal]]:
    """The order line's allocation parts (one row each), or a single pot for a line that was not split."""
    parts = [
        dict(r)
        for r in db.execute(
            text(
                "select seq, cost_centre_code, gl_code, amount from po_line_allocation "
                "where po_no = :p and line_no = :l order by seq"
            ),
            {"p": ln["po_no"], "l": ln["line_no"]},
        ).mappings()
    ]
    if not parts:
        return [(ln["cost_centre_code"], ln["gl_code"], None, amount)]
    shares = split_value([D(p["amount"]) for p in parts], amount)
    return [
        (p["cost_centre_code"] or ln["cost_centre_code"], p["gl_code"] or ln["gl_code"], int(p["seq"]), part)
        for p, part in zip(parts, shares, strict=True)
    ]


def shares_of(db: Session, po_no: str, line_no: int) -> list[Share]:
    """The request lines an order line serves, earliest need first, each with its cost centre and GL account (the
    order's own copy, `po_line_source`)."""
    return [
        Share(
            str(r["request_no"]),
            int(r["request_line_no"]),
            D(r["qty"]),
            r["cost_centre_code"],
            r["gl_code"],
        )
        for r in db.execute(
            text(
                "select request_no, request_line_no, qty, cost_centre_code, gl_code from po_line_source "
                "where po_no = :p and po_line_no = :l and status <> 'cancelled' "
                "order by coalesce(need_by, 'infinity'::date), request_no, request_line_no"
            ),
            {"p": po_no, "l": line_no},
        ).mappings()
    ]


def post_receipt(
    db: Session,
    gr_no: str,
    po_no: str,
    line_no: int,
    accepted: Decimal,
    as_of: date,
    actor: Actor,
    shares: list[Share] | None = None,
) -> dict[str, Any] | None:
    """A stocked line's goods were accepted: what they cost at the order price is spent, in the month of acceptance.
    Nothing for a line that is not a stocked item. The caller commits.

    A consolidated line is spent once for each request line it serves (`shares`, the accepted quantity already shared
    to them earliest need first), at that source's cost centre and GL account. A source whose request was split
    between cost centres is spent per part (`po_line_allocation`), shared to the paisa by
    `formulas/allocations.split_value`. A line with one source that was not split is one row, as it always was."""
    ln = _line(db, po_no, line_no)
    if ln is None or not ln["stocked"]:
        return None
    amount = receipt_actual(accepted, D(ln["unit_price"]))
    if amount is None:
        return None
    rows = []
    for request_no, request_line_no, cost_centre, gl_code, seq, part in _pots(db, ln, amount, shares):
        rows.append(
            _insert(
                db,
                actor,
                {
                    "invoice_no": None,
                    "source": "receipt",
                    "gr_no": gr_no,
                    "po_no": po_no,
                    "po_line_no": line_no,
                    "request_no": request_no,
                    "request_line_no": request_line_no,
                    "cost_centre_code": cost_centre,
                    "gl_code": gl_code,
                    "location_code": ln["ship_to_location"],
                    "event_period": _month(as_of),
                    "amount": part,
                    "allocation_seq": seq,
                },  # fmt: skip
                _month(as_of),
                locked_periods(db),
            )
        )
    audit.record(db, actor, "budget.actual", "goods_receipt", gr_no, after={"rows": rows})
    return rows[0] if len(rows) == 1 else {**rows[0], "rows": rows}


def post_reversal(
    db: Session,
    gr_no: str | None,
    po_no: str,
    line_no: int,
    qty: Decimal,
    as_of: date,
    source: str,
    actor: Actor,
    shares: list[Share] | None = None,
) -> dict[str, Any] | None:
    """A receipt reversal or a counted return takes back what a stocked line spent: minus at the order price in the
    month of the event (`source` receipt_reversal or return). Nothing for a line that is not stocked. What a
    consolidated line took back is charged off the request lines it came from (`shares`). The caller commits."""
    ln = _line(db, po_no, line_no)
    if ln is None or not ln["stocked"]:
        return None
    amount = receipt_reversal_actual(qty, D(ln["unit_price"]))
    if amount is None:
        return None
    rows = []
    for request_no, request_line_no, cost_centre, gl_code, seq, part in _pots(db, ln, amount, shares):
        rows.append(
            _insert(
                db,
                actor,
                {
                    "invoice_no": None,
                    "source": source,
                    "gr_no": gr_no,
                    "po_no": po_no,
                    "po_line_no": line_no,
                    "request_no": request_no,
                    "request_line_no": request_line_no,
                    "cost_centre_code": cost_centre,
                    "gl_code": gl_code,
                    "location_code": ln["ship_to_location"],
                    "event_period": _month(as_of),
                    "amount": part,
                    "allocation_seq": seq,
                },  # fmt: skip
                _month(as_of),
                locked_periods(db),
            )
        )
    audit.record(
        db,
        actor,
        "budget.actual",
        "goods_receipt" if gr_no else "po_line",
        gr_no or f"{po_no}/{line_no}",
        after={"rows": rows},
    )
    return rows[0] if len(rows) == 1 else {**rows[0], "rows": rows}


def _bill_lines(db: Session, invoice_no: str, actor: Actor, paid_on: date, received_on: date) -> list[dict[str, Any]]:
    """A bill without an order was paid: each line is spent from its own cost centre, GL and location, at its taxable
    value, in the month the bill was received (a locked month moves it to the next open one)."""
    rows: list[dict[str, Any]] = []
    locked, current, event = locked_periods(db), _month(paid_on), _month(received_on)
    for ln in db.execute(
        text(
            "select line_no, taxable, cost_centre_code, gl_code, location_code from invoice_line "
            "where invoice_no = :n and gl_code is not null order by line_no"
        ),
        {"n": invoice_no},
    ).mappings():
        rows.append(
            _insert(
                db,
                actor,
                {
                    "invoice_no": invoice_no,
                    "source": "payment",
                    "gr_no": None,
                    "po_no": None,
                    "po_line_no": ln["line_no"],
                    "request_no": None,
                    "request_line_no": None,
                    "cost_centre_code": ln["cost_centre_code"],
                    "gl_code": ln["gl_code"],
                    "location_code": ln["location_code"],
                    "event_period": event,
                    "amount": D(ln["taxable"]),
                    "allocation_seq": None,
                },
                current,
                locked,
            )
        )
    if rows:
        audit.record(db, actor, "budget.actual", "invoice", invoice_no, after={"rows": rows})
    return rows


def post_payment(db: Session, invoice_no: str, actor: Actor, paid_on: date) -> list[dict[str, Any]]:
    """An invoice was paid: its lines that are not stocked items are spent at their taxable value, and its freight and
    packing less a discount taken, in the month the invoice was received. A bill without an order posts each line from
    its own cost centre, GL and location. The caller commits."""
    inv = db.execute(
        text("select received_on, type, discount_taken, kind from invoice where no = :n"), {"n": invoice_no}
    ).first()
    if inv is None or inv[1] != "invoice":
        return []
    if inv[3] == "non_po":
        return _bill_lines(db, invoice_no, actor, paid_on, inv[0])
    lines = [
        dict(r)
        for r in db.execute(
            text(
                "select il.po_no, il.po_line_no, sum(il.taxable) as amount from invoice_line il where il.invoice_no = :n "
                "group by 1, 2 order by min(il.line_no)"
            ),
            {"n": invoice_no},
        ).mappings()
    ]
    rows: list[dict[str, Any]] = []
    locked, current, event = locked_periods(db), _month(paid_on), _month(inv[0])
    first: dict[str, Any] | None = None
    for il in lines:
        ln = _line(db, il["po_no"], il["po_line_no"])
        if ln is None:
            continue
        first = first or ln
        if ln["stocked"]:
            continue  # stock was spent when it was accepted (D-10)
        shares = shares_of(db, ln["po_no"], int(ln["line_no"]))
        for request_no, request_line_no, cost_centre, gl_code, seq, part in _pots(db, ln, D(il["amount"]), shares):
            rows.append(
                _insert(
                    db,
                    actor,
                    {
                        "invoice_no": invoice_no,
                        "source": "payment",
                        "gr_no": None,
                        "po_no": ln["po_no"],
                        "po_line_no": ln["line_no"],
                        "request_no": request_no,
                        "request_line_no": request_line_no,
                        "cost_centre_code": cost_centre,
                        "gl_code": gl_code,
                        "location_code": ln["ship_to_location"],
                        "event_period": event,
                        "amount": part,
                        "allocation_seq": seq,
                    },
                    current,
                    locked,
                )  # fmt: skip
            )
    charges = D(
        db.execute(
            text("select coalesce(sum(amount), 0) from invoice_charge where invoice_no = :n"), {"n": invoice_no}
        ).scalar_one()
    ) - D(inv[2] or 0)
    if charges and first is not None:  # freight and packing are spent too; a discount is spent less
        target = first
        if first["request_no"] is None:  # a consolidated line names no request: freight goes to its first source
            found = shares_of(db, first["po_no"], int(first["line_no"]))
            if found:
                target = {
                    **first,
                    "request_no": found[0].request_no,
                    "request_line_no": found[0].line_no,
                    "cost_centre_code": found[0].cost_centre_code or first["cost_centre_code"],
                    "gl_code": found[0].gl_code or first["gl_code"],
                }
        rows.append(
            _insert(
                db,
                actor,
                {
                    "invoice_no": invoice_no,
                    "source": "payment",
                    "gr_no": None,
                    "po_no": target["po_no"],
                    "po_line_no": None,
                    "request_no": target["request_no"],
                    "request_line_no": target["request_line_no"],
                    "cost_centre_code": target["cost_centre_code"],
                    "gl_code": target["gl_code"],
                    "location_code": target["ship_to_location"],
                    "event_period": event,
                    "amount": charges,
                    "allocation_seq": None,
                },
                current,
                locked,
            )  # fmt: skip
        )
    if rows:
        audit.record(db, actor, "budget.actual", "invoice", invoice_no, after={"rows": rows})
    return rows


def reverse_payment(db: Session, invoice_no: str, actor: Actor, on: date) -> list[dict[str, Any]]:
    """A settled payment was reversed: its actuals are taken back with a negative row each, in the month of the
    reversal. The caller commits."""
    rows = [
        dict(r)
        for r in db.execute(
            text(
                "select cost_centre_code, gl_code, period, event_period, po_no, po_line_no, request_no, "
                "request_line_no, location_code, amount from budget_actual "
                "where invoice_no = :n and source = 'payment' and amount > 0 order by id"
            ),
            {"n": invoice_no},
        ).mappings()
    ]
    made: list[dict[str, Any]] = []
    for row in rows:
        made.append(
            {
                "invoice_no": invoice_no,
                "source": "payment",
                "po_no": row["po_no"],
                "po_line_no": row["po_line_no"],
                "request_no": row["request_no"],
                "request_line_no": row["request_line_no"],
                "cost_centre_code": row["cost_centre_code"],
                "gl_code": row["gl_code"],
                "location_code": row["location_code"],
                "event_period": row["event_period"],
                "amount": -D(row["amount"]),
            }
        )
    if made:
        db.execute(
            text(
                "insert into budget_actual (invoice_no, source, cost_centre_code, gl_code, period, event_period, "
                "po_no, po_line_no, request_no, request_line_no, location_code, amount) values "
                "(:invoice_no, :source, :cost_centre_code, :gl_code, :period, :event_period, :po_no, :po_line_no, "
                ":request_no, :request_line_no, :location_code, :amount)"
            ),
            [dict(r, period=_month(on)) for r in made],
        )
        audit.record(db, actor, "budget.actual", "invoice", invoice_no, after={"reversed": made})
    return made
