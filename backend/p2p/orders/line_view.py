"""What the order page's Items and Delivery tabs say about each line, from `formulas/`: the price variance against a named
reference price, and the delivery schedule with what was dispatched and received into each slot.

The reference follows the order of trust of the estimate (`formulas/estimate.py`): the contract price the line was bought
at, else the last price paid before this order (as `orders/autopilot_release.py` compares prices), else the estimate the
request line carried. Nothing here decides anything; it only shows the figures the formulas give.
"""

from collections import defaultdict
from datetime import date, timedelta
from decimal import Decimal
from typing import Any

from sqlalchemy import text
from sqlalchemy.orm import Session

from p2p.formulas import delivery_schedule as schedule_rules
from p2p.formulas import po_variance
from p2p.formulas.calendar import IST
from p2p.sourcing import price_history


def _contract_price(line: dict[str, Any]) -> Decimal | None:
    return (
        Decimal(line["listed_price"]) if line.get("price_record_id") and line.get("listed_price") is not None else None
    )


def _variance(db: Session, po: dict[str, Any], line: dict[str, Any]) -> po_variance.Variance | None:
    prior_day = po["created_at"].astimezone(IST).date() - timedelta(days=1)
    paid = (
        price_history.last_paid_at(
            db, line["item_code"], po["ship_to_location"], line["uom"], prior_day, excluding=po["no"]
        )
        if line["item_code"]
        else None
    )
    estimate = Decimal(line["est_price"]) if line["est_price"] is not None else None
    reference = po_variance.pick_reference(_contract_price(line), (paid.price, paid.on) if paid else None, estimate)
    return (
        po_variance.line_variance(Decimal(line["qty"]), Decimal(line["unit_price"]), reference) if reference else None
    )


def _variance_json(qty: Decimal, price: Decimal, v: po_variance.Variance) -> dict[str, Any]:
    return {
        "kind": v.reference.kind,
        "reference_price": str(v.reference.price),
        "reference_on": v.reference.on.isoformat() if v.reference.on else None,
        "po_price": str(price),
        "per_unit": str(v.per_unit),
        "qty": str(qty),
        "amount": str(v.amount),
        "pct": str(v.pct) if v.pct is not None else None,
    }


def _promises(db: Session, po: dict[str, Any], lines: list[dict[str, Any]]) -> dict[int, list[schedule_rules.Promise]]:
    """Each line's promised slots: the supplier's dated quantities for this version when it gave them, else the line's
    one date (promised, else needed) for what is still ordered."""
    given: dict[int, list[schedule_rules.Promise]] = defaultdict(list)
    for r in db.execute(
        text(
            "select distinct on (po_line_no, promised_date) po_line_no, promised_date, promised_qty from po_commitment "
            "where po_no = :n and po_version = :v and promised_qty is not null and promised_date is not null "
            "order by po_line_no, promised_date, id desc"
        ),
        {"n": po["no"], "v": po["version"]},
    ).mappings():
        given[int(r["po_line_no"])].append(schedule_rules.Promise(r["promised_date"], Decimal(r["promised_qty"])))
    return {
        int(line["line_no"]): given.get(int(line["line_no"]))
        or [
            schedule_rules.Promise(
                line["promised_date"] or line["need_by"], Decimal(line["qty"]) - Decimal(line["short_closed_qty"] or 0)
            )
        ]
        for line in lines
    }


def _received(db: Session, po_no: str) -> dict[int, list[schedule_rules.Receipt]]:
    out: dict[int, list[schedule_rules.Receipt]] = defaultdict(list)
    for r in db.execute(
        text(
            "select x.po_line_no, g.no, (g.created_at at time zone 'Asia/Kolkata')::date as on, x.qty_accepted "
            "from gr_line x join goods_receipt g on g.no = x.gr_no "
            "where g.po_no = :n and g.status = 'posted' and coalesce(x.qty_accepted, 0) > 0 order by g.created_at, g.no"
        ),
        {"n": po_no},
    ).mappings():
        out[int(r["po_line_no"])].append(schedule_rules.Receipt(str(r["no"]), r["on"], Decimal(r["qty_accepted"])))
    return out


def rejected_by_line(db: Session, po_no: str) -> dict[int, Decimal]:
    """The quantity turned away at inspection on each order line, from the posted receipts: the one read the order page
    and the request page both use to say how much was rejected."""
    return {
        int(r["po_line_no"]): Decimal(r["rejected"])
        for r in db.execute(
            text(
                "select x.po_line_no, sum(coalesce(x.qty_rejected, 0)) as rejected from gr_line x "
                "join goods_receipt g on g.no = x.gr_no where g.po_no = :n and g.status = 'posted' group by x.po_line_no"
            ),
            {"n": po_no},
        ).mappings()
    }


def _dispatched(db: Session, po_no: str) -> dict[int, list[schedule_rules.Receipt]]:
    out: dict[int, list[schedule_rules.Receipt]] = defaultdict(list)
    for r in db.execute(
        text(
            "select d.po_line_no, coalesce(n.source_ref, n.invoice_no, n.lr_no, '#' || n.id::text) as ref, n.shipped_on, d.qty "
            "from dispatch_note n join dispatch_note_line d on d.note_id = n.id where n.po_no = :n order by n.shipped_on, n.id"
        ),
        {"n": po_no},
    ).mappings():
        out[int(r["po_line_no"])].append(schedule_rules.Receipt(str(r["ref"]), r["shipped_on"], Decimal(r["qty"])))
    return out


def _moved(db: Session, po_no: str) -> dict[int, date]:
    """The date a supplier's accepted change moved a line's delivery from."""
    out: dict[int, date] = {}
    for r in db.execute(
        text(
            "select po_line_no, old_value from po_change where po_no = :n and kind = 'date' and status = 'accepted' "
            "and po_line_no is not null and old_value is not null order by id"
        ),
        {"n": po_no},
    ).mappings():
        out.setdefault(int(r["po_line_no"]), date.fromisoformat(str(r["old_value"])[:10]))
    return out


def _piece(p: schedule_rules.Receipt) -> dict[str, str]:
    return {"ref": p.ref, "on": p.on.isoformat(), "qty": str(p.qty)}


def details(db: Session, po: dict[str, Any], lines: list[dict[str, Any]], today: date) -> dict[str, Any]:
    """Per line number: its variance (when a reference exists) and its schedule; and the variance of the whole order."""
    live = [line for line in lines if line["status"] != "cancelled"]
    promises, received, dispatched, moved = (
        _promises(db, po, live), _received(db, po["no"]), _dispatched(db, po["no"]), _moved(db, po["no"])
    )  # fmt: skip
    per_line: dict[int, dict[str, Any]] = {}
    found: list[tuple[Decimal, po_variance.Variance]] = []
    for line in live:
        no, qty = int(line["line_no"]), Decimal(line["qty"])
        variance = _variance(db, po, line)
        if variance:
            found.append((qty, variance))
        slots = schedule_rules.schedule(promises[no], received[no], today=today)
        shipped = schedule_rules.schedule(promises[no], dispatched[no], today=today)
        per_line[no] = {
            "variance": _variance_json(qty, Decimal(line["unit_price"]), variance) if variance else None,
            "schedule": [
                {
                    "on": s.on.isoformat() if s.on else None,
                    "qty": str(s.qty),
                    "state": s.state,
                    "short": str(s.short),
                    "received": [_piece(p) for p in s.received],
                    "dispatched": [_piece(p) for p in shipped[i].received],
                    "moved_from": moved[no].isoformat() if no in moved and i == 0 else None,
                }
                for i, s in enumerate(slots)
            ],
        }
    amount, pct = po_variance.total_variance(found)
    return {
        "lines": per_line,
        "glance": _glance(live, per_line, sum(rejected_by_line(db, po["no"]).values(), Decimal(0))),
        "total": {
            "amount": str(amount),
            "pct": str(pct) if pct is not None else None,
            "missing": len(live) - len(found),
        }
        if found
        else None,
    }


def _glance(live: list[dict[str, Any]], per_line: dict[int, dict[str, Any]], rejected: Decimal) -> dict[str, Any]:
    """The four figures above the Delivery table: the next promised date, dispatch notes, receipts (with what was
    rejected), what is outstanding (all of it still to come, `short` being the part whose promised day has passed)."""
    open_slots: list[tuple[str, str, dict[str, Any]]] = []
    refs: dict[str, str] = {}
    received_refs: dict[str, str] = {}
    ordered = got = short = Decimal(0)
    for line in live:
        for slot in per_line[int(line["line_no"])]["schedule"]:
            qty, taken = Decimal(slot["qty"]), sum((Decimal(r["qty"]) for r in slot["received"]), Decimal(0))
            ordered, got, short = ordered + qty, got + taken, short + Decimal(slot["short"])
            if taken < qty:
                open_slots.append((slot["on"] or "9999-12-31", str(line["description"]), slot))
            refs.update({r["ref"]: f"{line['description']} · {r['on']}" for r in slot["dispatched"]})
            received_refs.update({r["ref"]: r["on"] for r in slot["received"]})
    open_slots.sort(key=lambda item: item[0])
    units = {line["uom"] for line in live}
    nxt = open_slots[0] if open_slots else None
    return {
        "next": {"on": nxt[2]["on"], "item": nxt[1], "qty": nxt[2]["qty"]} if nxt else None,
        "dispatch": {"count": len(refs), "latest": list(refs.values())[-1] if refs else None},
        "receipts": {
            "count": len(received_refs),
            "last_on": max(received_refs.values()) if received_refs else None,
            "received": str(got),
            "ordered": str(ordered),
            "rejected": str(rejected),
            "uom": next(iter(units)) if len(units) == 1 else None,
        },
        "outstanding": {"qty": str(ordered - got), "short": str(short), "to_come": str(ordered - got - short)},
    }
