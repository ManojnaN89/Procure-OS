"""The request lines behind an order line (WP10 A11.5): sharing what arrives, and a cancelled one leaving the order.

A consolidated `po_line` serves several request lines (`po_line_source`). This module is the one place that reads them:
`formulas/sources.py` shares a quantity earliest need first (a receipt) or latest need first (a rejection taken back),
and the writes here keep each source's received quantity and status, so a budget charge, a request's cover and a
supplier's figure all speak of one request line at a time.

A source whose request line is cancelled stops without touching the order: the order line is reduced only when a person
approves the `po.reduce_source` proposal (6.4), and a source whose goods have all come closes instead.
"""

from collections.abc import Callable, Sequence
from datetime import date
from decimal import Decimal
from typing import Any

from sqlalchemy import text
from sqlalchemy.orm import Session

from p2p.approvals.workflow import org_code_of
from p2p.formulas import receiving as receiving_rules
from p2p.formulas import sources as fs
from p2p.formulas.money import format_qty
from p2p.platform import audit, proposals
from p2p.platform.sod import Actor

ZERO = Decimal(0)
LIVE = ("open", "part_received", "received")  # a source whose goods may still come
REDUCE = "po.reduce_source"


def rows(db: Session, po_no: str, line_no: int, *, live_only: bool = True) -> list[dict[str, Any]]:
    """The sources of an order line, earliest need first, with their cost centre and GL account."""
    sql = (
        "select id, request_no, request_line_no, qty, received_qty, need_by, cost_centre_code, gl_code, status "
        "from po_line_source where po_no = :p and po_line_no = :l"
    )
    if live_only:
        sql += " and status = any(:live)"
    return [
        dict(r)
        for r in db.execute(
            text(sql + " order by coalesce(need_by, 'infinity'::date), request_no, request_line_no"),
            {"p": po_no, "l": line_no, "live": list(LIVE)},
        ).mappings()
    ]


def _sources(found: list[dict[str, Any]]) -> list[fs.Source]:
    return [
        fs.Source(str(r["request_no"]), int(r["request_line_no"]), Decimal(r["qty"]), Decimal(r["received_qty"]),
                  r["need_by"] or date.max)
        for r in found
    ]  # fmt: skip


def _share(r: dict[str, Any], qty: Decimal) -> fs.Share:
    return fs.Share(str(r["request_no"]), int(r["request_line_no"]), qty, r["cost_centre_code"], r["gl_code"])


def receive(db: Session, po_no: str, line_no: int, qty: Decimal) -> list[fs.Share]:
    """What was accepted on an order line goes to its sources earliest need first, each up to what it still needs;
    the sources that receive nothing are left as they are. The caller commits. Returns what each one took."""
    return _move(db, po_no, line_no, qty, fs.spread)


def take_back(db: Session, po_no: str, line_no: int, qty: Decimal) -> list[fs.Share]:
    """A quantity counted back off an order line (a return, a reversal) comes off the least urgent source first,
    never below what that source has actually received. The caller commits. Returns what each one gave back."""
    return _move(db, po_no, line_no, qty, fs.return_of, back=True)


def _move(
    db: Session,
    po_no: str,
    line_no: int,
    qty: Decimal,
    share: Callable[[Decimal, Sequence[fs.Source]], list[fs.Allocation]],
    *,
    back: bool = False,
) -> list[fs.Share]:
    found = rows(db, po_no, line_no)
    if not found or qty <= 0:
        return []
    by_key = {(str(r["request_no"]), int(r["request_line_no"])): r for r in found}
    moved: list[fs.Share] = []
    for request_no, source_line, part in share(qty, _sources(found)):
        r = by_key[(request_no, source_line)]
        received = Decimal(r["received_qty"]) - part if back else Decimal(r["received_qty"]) + part
        received = max(received, ZERO)
        db.execute(
            text("update po_line_source set received_qty = :r, status = :s where id = :i"),
            {"r": received, "s": receiving_rules.line_status(Decimal(r["qty"]), received), "i": int(r["id"])},
        )
        moved.append(_share(r, part))
    return moved


def request_line_cancelled(
    db: Session, request_no: str, line_no: int, reason: str, *, tenant: str | None = None, actor: Actor = audit.SYSTEM
) -> list[dict[str, Any]]:
    """The request line behind an order source was cancelled: its source stops, nothing is written on the order itself.
    A source that still had something to come is a `po.reduce_source` proposal for the order's band; one that has all
    arrived (or more) closes instead. The caller commits. Returns what it did to each source."""
    out: list[dict[str, Any]] = []
    found = [
        dict(r)
        for r in db.execute(
            text(
                "select * from po_line_source where request_no = :r and request_line_no = :l and status = any(:live) "
                "order by need_by, po_no, po_line_no"
            ),
            {"r": request_no, "l": line_no, "live": list(LIVE)},
        ).mappings()
    ]
    for source in found:
        remaining = Decimal(source["qty"]) - Decimal(source["received_qty"])
        if remaining <= 0:
            db.execute(text("update po_line_source set status = 'closed' where id = :i"), {"i": int(source["id"])})
            out.append({"po_no": source["po_no"], "line": source["po_line_no"], "action": "closed"})
            continue
        db.execute(text("update po_line_source set status = 'cancelled' where id = :i"), {"i": int(source["id"])})
        pid = proposals.propose(
            db,
            actor,
            action=REDUCE,
            summary=(
                f"Reduce {source['po_no']} line {source['po_line_no']} by {format_qty(remaining)}: "
                f"{request_no} line {line_no} was cancelled"
            ),
            payload={
                "po_no": str(source["po_no"]),
                "line_no": int(source["po_line_no"]),
                "request_no": request_no,
                "request_line_no": line_no,
                "qty": str(remaining),
                "tenant": tenant,
                "reason": reason,
            },
            required_permission="po.approve",
            risk="medium",
            document=str(source["po_no"]),
        )
        out.append(
            {
                "po_no": source["po_no"],
                "line": source["po_line_no"],
                "action": "proposed",
                "proposal": pid,
                "qty": str(remaining),
            }
        )
        audit.record(
            db,
            actor,
            "po.source_cancelled",
            "po",
            str(source["po_no"]),
            after={"line": source["po_line_no"], "request": request_no, "request_line": line_no, "proposal": pid,
                   "qty": str(remaining)},
            reason=reason,
        )  # fmt: skip
    return out


@proposals.guard(REDUCE)
def _may_reduce(db: Session, payload: dict[str, Any], actor: Actor) -> None:
    """Reducing the order is the band's decision, never the order's makers."""
    if actor.kind == "user":
        from p2p.orders import workflow  # noqa: PLC0415 - workflow builds on the order service

        po = dict(db.execute(text("select * from po where no = :n"), {"n": str(payload["po_no"])}).mappings().one())
        workflow.refuse_outside_band(db, po, org_code_of(db, int(actor.id)))


@proposals.executor(REDUCE)
def _reduce_source(db: Session, payload: dict[str, Any], actor: Actor) -> dict[str, Any]:
    """A person accepted that the cancelled source leaves the order: the line is revised (through the same revision
    path, so the band's rules decide whether the new version needs their approval again) and the source keeps only
    what it has received."""
    from p2p.orders import changes  # noqa: PLC0415 - a revision is the order change service

    _may_reduce(db, payload, actor)
    po_no, line_no = str(payload["po_no"]), int(payload["line_no"])
    source = (
        db.execute(
            text(
                "select * from po_line_source where po_no = :p and po_line_no = :l and request_no = :r "
                "and request_line_no = :rl for update"
            ),
            {"p": po_no, "l": line_no, "r": str(payload["request_no"]), "rl": int(payload["request_line_no"])},
        )
        .mappings()
        .first()
    )
    if source is None or source["status"] != "cancelled":
        raise changes.ChangeError("this source is no longer cancelled: there is nothing to reduce")
    line = (
        db.execute(
            text("select * from po_line where po_no = :p and line_no = :l for update"),
            {"p": po_no, "l": line_no},
        )
        .mappings()
        .one()
    )
    received = Decimal(source["received_qty"])
    remaining = Decimal(source["qty"]) - received
    new_qty = Decimal(line["qty"]) - remaining
    if new_qty <= 0:  # nothing else was on the line: it goes, with no revision to the supplier
        db.execute(text("update po_line set status = 'cancelled' where po_no = :p and line_no = :l"),
                   {"p": po_no, "l": line_no})  # fmt: skip
        audit.record(
            db, actor, "po.line_cancelled", "po", po_no,
            after={"line": line_no, "request": str(payload["request_no"])},
            reason=str(payload.get("reason") or "its only source was cancelled"),
        )  # fmt: skip
        db.commit()
        return {"po_no": po_no, "line": line_no, "status": "cancelled"}
    result = changes.revise(
        db,
        payload.get("tenant"),
        po_no,
        int(actor.id),
        str(payload.get("reason") or f"{payload['request_no']} was cancelled"),
        [changes.LineChange(line_no, qty=new_qty)],
    )
    db.execute(
        text(
            "update po_line set status = case when received_qty >= qty then 'received' else 'part_received' end "
            "where po_no = :p and line_no = :l and status in ('open', 'part_received')"
        ),
        {"p": po_no, "l": line_no},
    )
    db.commit()
    return {"po_no": po_no, "line": line_no, "qty": str(new_qty), "version": result["version"],
            "status": result["status"]}  # fmt: skip
