"""What came in against purchase order lines and what the quality check made of it, for the three steps every trail
shows after the order: goods received, quality check, accepted into stock.

Received counts every posted receipt line (rejected goods too); waiting is what no inspection has decided yet; accepted
is what the order line counts as received (net of goods sent back after acceptance). A line stays open until the accepted
quantity covers what was ordered (less any short-close). Read only.
"""

from collections.abc import Iterable
from dataclasses import dataclass
from decimal import Decimal
from typing import Any

from sqlalchemy import text
from sqlalchemy.orm import Session

from p2p.formulas.money import format_qty
from p2p.formulas.words import count, unit_words
from p2p.mrp.buy_preview import short_name

ZERO = Decimal(0)


@dataclass(frozen=True)
class LineCheck:
    """One purchase order line: ordered, received, waiting for inspection, accepted and rejected, in the line's unit."""

    po_no: str
    line_no: int
    uom: str
    ordered: Decimal
    received: Decimal = ZERO
    waiting: Decimal = ZERO
    passed: Decimal = ZERO  # accepted by the receipt or its inspection
    rejected: Decimal = ZERO
    accepted: Decimal = ZERO  # what the order line counts as received now
    returned_to: str | None = None  # the supplier, when the rejected goods are on a return
    return_sent: bool = False
    receipts: tuple[str, ...] = ()


_LINES = """
    select pl.po_no, pl.line_no, coalesce(pl.uom, '') as uom, pl.qty - coalesce(pl.short_closed_qty, 0) as ordered,
           pl.received_qty as accepted, coalesce(v.trade_name, v.legal_name) as supplier, p.supplier_code,
           coalesce(sum(g.qty_received), 0) as received,
           coalesce(sum(g.qty_received) filter (where g.qty_accepted is null), 0) as waiting,
           coalesce(sum(g.qty_accepted), 0) as passed,
           coalesce(sum(g.qty_rejected), 0) as rejected,
           coalesce(array_agg(distinct g.gr_no) filter (where g.gr_no is not null), '{}') as receipts
    from po_line pl join po p on p.no = pl.po_no
    left join supplier v on v.code = p.supplier_code
    left join (
        select l.* from gr_line l join goods_receipt h on h.no = l.gr_no where h.status = 'posted'
    ) g on g.po_no = pl.po_no and g.po_line_no = pl.line_no
    where pl.status <> 'cancelled' and p.status not in ('cancelled', 'rejected') and {where}
    group by pl.po_no, pl.line_no, pl.uom, pl.qty, pl.short_closed_qty, pl.received_qty, v.trade_name, v.legal_name,
             p.supplier_code
    order by pl.po_no, pl.line_no
"""

# the order lines behind requests: their own lines and the lines of combined orders that carry them
_FOR_REQUESTS = """
    (pl.request_no = any(:reqs) or exists (
        select 1 from po_line_source s where s.po_no = pl.po_no and s.po_line_no = pl.line_no
        and s.request_no = any(:reqs) and s.status <> 'cancelled'
    ))
"""


def for_requests(db: Session, numbers: Iterable[str]) -> list[LineCheck]:
    """The order lines made for these purchase requests, with what came in and what the quality check decided."""
    reqs = sorted(set(numbers))
    return _read(db, _FOR_REQUESTS, {"reqs": reqs}) if reqs else []


def for_lines(db: Session, keys: Iterable[tuple[str, int]]) -> list[LineCheck]:
    """These order lines (order number, line number), with what came in and what the quality check decided."""
    wanted = sorted(set(keys))
    if not wanted:
        return []
    where = "(pl.po_no, pl.line_no) in (select * from unnest(cast(:pos as text[]), cast(:lines as int[])))"
    return _read(db, where, {"pos": [k[0] for k in wanted], "lines": [k[1] for k in wanted]})


def _read(db: Session, where: str, params: dict[str, Any]) -> list[LineCheck]:
    found = [dict(r) for r in db.execute(text(_LINES.replace("{where}", where)), params).mappings()]  # noqa: S608
    returns = _returns(db, sorted({str(r["po_no"]) for r in found}))
    out = []
    for r in found:
        sent = returns.get((str(r["po_no"]), int(r["line_no"])))
        out.append(
            LineCheck(
                str(r["po_no"]),
                int(r["line_no"]),
                str(r["uom"]),
                Decimal(r["ordered"]),
                received=Decimal(r["received"]),
                waiting=Decimal(r["waiting"]),
                passed=Decimal(r["passed"]),
                rejected=Decimal(r["rejected"]),
                accepted=Decimal(r["accepted"] or 0),
                returned_to=short_name(r["supplier"], str(r["supplier_code"])) if sent is not None else None,
                return_sent=bool(sent),
                receipts=tuple(sorted(r["receipts"])),
            )
        )
    return out


def _returns(db: Session, po_nos: list[str]) -> dict[tuple[str, int], bool]:
    """Order lines with goods on a return to the supplier: True once the return has left."""
    if not po_nos:
        return {}
    out: dict[tuple[str, int], bool] = {}
    for po_no, line_no, status in db.execute(
        text(
            "select l.po_no, l.po_line_no, r.status from supplier_return_line l join supplier_return r on r.no = l.return_no "
            "where l.po_no = any(:p) and l.po_line_no is not null and r.status <> 'cancelled'"
        ),
        {"p": po_nos},
    ):
        key = (str(po_no), int(line_no))
        out[key] = out.get(key, False) or status == "dispatched"
    return out


# ---- the words of the three steps ------------------------------------------------------------------------------


def _amounts(lines: list[LineCheck], field: str) -> str:
    """A quantity summed per unit: '20 kg', or '20 kg, 5 pcs' across units."""
    by_unit: dict[str, Decimal] = {}
    for line in lines:
        by_unit[line.uom] = by_unit.get(line.uom, ZERO) + getattr(line, field)
    shown = [f"{format_qty(qty)} {unit_words(uom)}".strip() for uom, qty in by_unit.items() if qty]
    return ", ".join(shown) or "0"


def _of(lines: list[LineCheck], field: str, verb: str, done: bool) -> str:
    """'40 of 40 kg accepted', '20 of 40 kg accepted · 20 to come'; across units, the lines done in full."""
    units = {line.uom for line in lines}
    if len(units) > 1:
        full = sum(getattr(line, field) >= line.ordered for line in lines)
        return f"{full} of {count(len(lines), 'line')} {verb} in full"
    have = sum((getattr(line, field) for line in lines), ZERO)
    ordered = sum((line.ordered for line in lines), ZERO)
    uom = lines[0].uom
    words = f"{format_qty(have)} of {format_qty(ordered)} {unit_words(uom)}".strip() + f" {verb}"
    left = sum((max(line.ordered - getattr(line, field), ZERO) for line in lines), ZERO)
    return words if done or not left else f"{words} · {format_qty(left)} to come"


def steps(lines: list[LineCheck]) -> dict[str, Any]:
    """Goods received, quality check and accepted into stock for these order lines: each done or not, with its lines of
    words, and the receipts behind them. Nothing ordered yet: every step is 'Not started'."""
    not_started = {"done": False, "lines": ["Not started"]}
    receipts = sorted({no for line in lines for no in line.receipts})
    if not lines or not any(line.received for line in lines):
        return {"received": not_started, "quality": not_started, "stock": not_started, "receipts": receipts}
    all_in = all(line.received >= line.ordered for line in lines)
    waiting = [line for line in lines if line.waiting]
    rejected = [line for line in lines if line.rejected]
    inspected = any(line.passed or line.rejected for line in lines)
    quality: list[str] = []
    if waiting:
        quality.append(f"Waiting for inspection: {_amounts(waiting, 'waiting')}")
    if inspected:
        returned = [line for line in rejected if line.returned_to]
        if returned:
            quality.append(f"Accepted {_amounts(lines, 'passed')}")
            whom = ", ".join(dict.fromkeys(str(line.returned_to) for line in returned))
            sent = all(line.return_sent for line in returned)
            quality.append(
                f"Rejected {_amounts(rejected, 'rejected')} · {'returned to' if sent else 'to go back to'} {whom}"
            )
        elif rejected:
            quality.append(f"Accepted {_amounts(lines, 'passed')} · rejected {_amounts(rejected, 'rejected')}")
        else:
            quality.append(f"Accepted {_amounts(lines, 'passed')}")
    stocked = all(line.accepted >= line.ordered for line in lines)
    return {
        "received": {"done": all_in, "lines": [_of(lines, "received", "received", all_in)]},
        # checked once everything has come in and no inspection is left to do
        "quality": {"done": all_in and not waiting, "lines": quality},
        "stock": {"done": stocked, "lines": [_of(lines, "accepted", "accepted", stocked)]},
        "receipts": receipts,
    }
