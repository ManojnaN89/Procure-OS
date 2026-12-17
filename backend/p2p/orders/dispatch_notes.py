"""Dispatch notes: what the supplier says it has shipped against an order, so the store expects it.

A supplier records a dispatch from the link it gets once it has accepted the order, or says so in a reply that the
supplier-mail agent reads (a model copies the quantities and numbers; code checks them against the order). A note has the
quantity per line, the date shipped, the vehicle or LR/AWB number, the supplier's invoice number if there is one, and
when it should arrive. A note may be for part of what is still to come: then the rest stays open and the supplier gets a
link for the next one. A note never receives anything: the store counts the goods when they arrive.
"""

import json
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal, InvalidOperation
from typing import Any

from sqlalchemy import text
from sqlalchemy.orm import Session

from p2p.formulas.calendar import business_today
from p2p.formulas.money import format_qty
from p2p.orders import supplier_links
from p2p.platform import audit, notifications, permissions
from p2p.platform.sod import Actor
from p2p.receiving import kinds

OPEN_STATUSES = ("sent", "acknowledged", "part_received")


class DispatchNoteError(Exception):
    def __init__(self, message: str, status: int = 422) -> None:
        super().__init__(message)
        self.status = status


@dataclass
class Recorded:
    note_id: int
    still_to_ship: dict[int, Decimal] = field(default_factory=dict)  # line -> quantity not yet shipped or received

    notified: bool = False
    replayed: bool = False

    @property
    def partial(self) -> bool:
        return any(q > 0 for q in self.still_to_ship.values())


# A receipt that predates a dispatch note cannot be a receipt of that shipment.
SHIPMENT_JOIN = """
    left join lateral (
        select max(d.total_shipped) as qty, max(d.eta) as eta,
               max(d.accepted_before + d.shipped_since) as covered
        from (
            select sum(d.qty) over () as total_shipped, n.expected_on as eta,
                   least(d.accepted_at_dispatch, l.received_qty) as accepted_before,
                   sum(d.qty) over (order by n.id rows between current row and unbounded following) as shipped_since
            from dispatch_note_line d join dispatch_note n on n.id = d.note_id
            where n.po_no = l.po_no and n.po_version = p.version and d.po_line_no = l.line_no
        ) d
    ) shipping on true
"""


def to_ship(db: Session, po_no: str) -> dict[int, dict[str, Any]]:
    """Open lines with what is still to ship: ordered less the larger of what was received and what notes say was sent."""
    rows = db.execute(
        text(
            f"""select l.line_no, l.description, l.uom, l.qty, l.received_qty, l.short_closed_qty,
                       coalesce(shipping.qty, 0) as shipped, coalesce(shipping.covered, 0) as covered
                from po_line l join po p on p.no = l.po_no
                {SHIPMENT_JOIN}
                where l.po_no = :p and l.status in ('open', 'part_received') order by l.line_no"""  # noqa: S608
        ),
        {"p": po_no},
    ).mappings()
    services = kinds.service_lines(db, po_no)
    out: dict[int, dict[str, Any]] = {}
    for r in rows:
        if r["line_no"] in services:
            continue
        left = (
            Decimal(r["qty"]) - Decimal(r["short_closed_qty"]) - max(Decimal(r["received_qty"]), Decimal(r["covered"]))
        )
        out[int(r["line_no"])] = {**dict(r), "left": max(left, Decimal(0))}
    return out


def record(
    db: Session,
    tenant: str,
    po_no: str,
    quantities: dict[int, Decimal],
    *,
    shipped_on: date,
    actor: Actor,
    source: str,
    expected_on: date | None = None,
    vehicle: str | None = None,
    lr_no: str | None = None,
    invoice_no: str | None = None,
    email_id: int | None = None,
    link: supplier_links.Link | None = None,
    replay_link: bool = True,
    version: int | None = None,
    source_ref: str | None = None,
    supplier_code: str | None = None,
    on: date | None = None,
) -> Recorded:
    """Store a dispatch note against the order and tell the store and the buyer. With `link`, the link is used up."""
    po = db.execute(
        text("select status, buyer, version, supplier_code, ship_to_location from po where no = :n for update"),
        {"n": po_no},
    ).first()
    if po is None:
        raise DispatchNoteError(f"{po_no} does not exist", 404)
    if link is not None:
        row = supplier_links.check(db, link, lock=True, allow_recorded=replay_link)
        version, source_ref, supplier_code = int(row["po_version"]), str(link.id), link.supplier_code
    if supplier_code is not None and supplier_code != po.supplier_code:
        raise DispatchNoteError(f"{po_no} does not exist", 404)
    version = int(po.version) if version is None else version
    source_ref = source_ref if source_ref is not None else str(email_id) if email_id is not None else None
    identity = {"p": po_no, "version": version, "src": source, "ref": source_ref}
    wanted = {n: q for n, q in quantities.items() if q is not None and (not q.is_finite() or q != 0)}
    submitted_lines = {str(n): str(q.normalize()) for n, q in wanted.items() if q.is_finite()}
    submitted = {
        "lines": submitted_lines,
        "shipped_on": str(shipped_on),
        "expected_on": str(expected_on),
        "vehicle": _clean(vehicle),
        "lr_no": _clean(lr_no),
        "invoice_no": _clean(invoice_no),
    }
    if source_ref is not None:
        existing = db.execute(
            text(
                "select id, result from dispatch_note where po_no = :p and po_version = :version "
                "and source = :src and source_ref = :ref"
            ),
            identity,
        ).first()
        if existing:
            if existing.result["submitted"] != submitted or len(wanted) != len(submitted_lines):
                raise DispatchNoteError("This dispatch reference has already been used for another shipment.", 409)
            return Recorded(
                existing.id,
                {int(n): Decimal(q) for n, q in existing.result["still"].items()},
                existing.result["notified"],
                replayed=True,
            )
    if link is not None and row["used_at"] is not None:
        raise supplier_links.LinkError("this link has already been used: it works once")
    if version != po.version:
        raise DispatchNoteError(f"{po_no} has changed. Use the current version.", 409)
    if po.status not in OPEN_STATUSES:
        raise DispatchNoteError(f"{po_no} is {po.status}: nothing is waiting to be shipped")
    open_lines = to_ship(db, po_no)
    problem = _problem(wanted, open_lines, shipped_on, expected_on, on=on)
    if problem:
        db.rollback()
        raise DispatchNoteError(problem)
    note_id = int(
        db.execute(
            text(
                "insert into dispatch_note (po_no, shipped_on, expected_on, vehicle_no, lr_no, invoice_no, source, email_id, "
                "recorded_by, po_version, source_ref) values (:p, :s, :e, :v, :lr, :inv, :src, :em, :by, :version, :ref) returning id"
            ),
            {
                **identity, "s": shipped_on, "e": expected_on, "v": _clean(vehicle), "lr": _clean(lr_no),
                "inv": _clean(invoice_no), "src": source, "em": email_id, "by": actor.id,
            },
        ).scalar_one()
    )  # fmt: skip
    for line_no, qty in wanted.items():
        db.execute(
            text(
                "insert into dispatch_note_line (note_id, po_line_no, qty, accepted_at_dispatch) values (:n, :l, :q, :a)"
            ),
            {"n": note_id, "l": line_no, "q": qty, "a": open_lines[line_no]["received_qty"]},
        )
    still = {n: ln["left"] - wanted.get(n, Decimal(0)) for n, ln in open_lines.items()}
    if link is not None:
        supplier_links.use(db, link, "dispatch")
    audit.record(
        db, actor, "po.dispatch_note", "po", po_no,
        after={
            "note": note_id, "lines": {str(n): q for n, q in wanted.items()}, "shipped_on": shipped_on,
            "expected_on": expected_on, "vehicle": vehicle, "lr_no": lr_no, "invoice_no": invoice_no, "source": source,
            "still_to_ship": {str(n): q for n, q in still.items()},
        },
    )  # fmt: skip
    recipients = _recipients(db, tenant, po.buyer, po.ship_to_location)
    db.execute(
        text("update dispatch_note set result = cast(:result as jsonb) where id = :id"),
        {
            "id": note_id,
            "result": json.dumps(
                {"still": {n: str(q) for n, q in still.items()}, "notified": bool(recipients), "submitted": submitted}
            ),
        },
    )
    with Session(db.connection(), join_transaction_mode="create_savepoint") as notification_db:
        _tell_store(notification_db, tenant, po_no, open_lines, wanted, shipped_on, expected_on, recipients)
    db.commit()
    return Recorded(note_id, still, bool(recipients))


def _clean(value: str | None) -> str | None:
    return (value or "").strip()[:60] or None


def _problem(
    wanted: dict[int, Decimal],
    open_lines: dict[int, dict[str, Any]],
    shipped_on: date,
    expected_on: date | None,
    *,
    on: date | None = None,
) -> str | None:
    if not wanted:
        return "say how much was shipped on at least one line"
    for line_no, qty in wanted.items():
        line = open_lines.get(line_no)
        if line is None:
            return f"line {line_no} is not an open line of the order"
        if not qty.is_finite() or qty <= 0:
            return f"line {line_no}: the quantity shipped must be more than zero"
        if qty > line["left"]:
            return f"line {line_no}: {format_qty(qty)} is more than the {format_qty(line['left'])} still to ship"
        if qty != qty.quantize(Decimal("0.0001")):
            return f"line {line_no}: the quantity exceeds the supported precision"
    if shipped_on > (on or business_today()):
        return "the date shipped cannot be in the future"
    if expected_on is not None and expected_on < shipped_on:
        return "the goods cannot arrive before they are shipped"
    return None


def _tell_store(
    db: Session,
    tenant: str,
    po_no: str,
    open_lines: dict[int, dict[str, Any]],
    wanted: dict[int, Decimal],
    shipped_on: date,
    expected_on: date | None,
    recipients: set[int],
) -> None:
    """Everyone who receives goods sees it in the app (no email: it is on their receiving page too)."""
    what = ", ".join(
        f"{format_qty(q)} {open_lines[n]['uom'] or ''} {open_lines[n]['description']}".replace("  ", " ")
        for n, q in wanted.items()
    )
    when = f", expected {expected_on:%d %b %Y}" if expected_on else ""
    for user_id in sorted(recipients):
        notifications.notify(
            db, tenant, user_id, "order", f"On the way: {po_no}", f"Shipped {shipped_on:%d %b %Y}: {what}{when}.",
            link="#/receiving", email=False,
        )  # fmt: skip


def _recipients(db: Session, tenant: str, buyer: str | None, location: str) -> set[int]:
    recipients = {
        int(uid)
        for uid in db.execute(text("select distinct user_id from user_role")).scalars()
        if permissions.can(db, uid, "grn.create", location=location)
    }
    if buyer and (uid := notifications.login_of(db, tenant, buyer)):
        recipients.add(uid)
    return recipients


def record_dispatch(
    db: Session,
    tenant: str,
    po_no: str,
    version: int,
    *,
    principal: dict[str, str],
    source: str,
    source_ref: str,
    shipped_on: date,
    expected_on: date | None,
    quantities: dict[int, str],
    vehicle: str | None = None,
    lr_no: str | None = None,
    invoice_no: str | None = None,
    on: date | None = None,
) -> dict[str, Any]:
    if (
        principal.get("channel") != source
        or source not in {"link", "mail", "portal", "replay"}
        or not (principal.get("auth_ref") and principal.get("supplier_code") and source_ref)
    ):
        raise DispatchNoteError("A verified supplier identity is required.", 403)
    try:
        amounts = {int(line): Decimal(qty) for line, qty in quantities.items() if isinstance(qty, str)}
    except (InvalidOperation, ValueError):
        raise DispatchNoteError("Enter quantities as decimal strings.") from None
    if len(amounts) != len(quantities) or any(not qty.is_finite() or qty <= 0 for qty in amounts.values()):
        raise DispatchNoteError("Enter quantities as decimal strings.")
    done = record(
        db,
        tenant,
        po_no,
        amounts,
        shipped_on=shipped_on,
        expected_on=expected_on,
        vehicle=vehicle,
        lr_no=lr_no,
        invoice_no=invoice_no,
        actor=Actor("service", f"supplier:{principal['supplier_code']}"),
        source=source,
        source_ref=source_ref,
        version=version,
        supplier_code=principal["supplier_code"],
        on=on,
    )
    return {
        "note_id": done.note_id,
        "po_no": po_no,
        "version": version,
        "still_to_ship": {n: str(q) for n, q in done.still_to_ship.items()},
        "notified": done.notified,
    }


def notes(db: Session, po_no: str, *, version: int | None = None, supplier: str | None = None) -> list[dict[str, Any]]:
    """The dispatch notes of an order, newest first, with their lines, for the order page and the store."""
    out: list[dict[str, Any]] = []
    shipment_end: dict[int, Decimal] = {}
    for n in db.execute(
        text("""
            select n.* from dispatch_note n where n.po_no = :p
            and (cast(:v as integer) is null or n.po_version = :v)
            and (cast(:supplier as text) is null or exists (
                select 1 from po_version v join po p on p.no = v.po_no
                where v.po_no = n.po_no and v.version = n.po_version and v.sent_at is not null
                  and coalesce(v.snapshot ->> 'supplier_code', p.supplier_code) = :supplier
            ))
            order by n.id
        """),
        {"p": po_no, "v": version, "supplier": supplier},
    ).mappings():
        lines = db.execute(
            text(
                "select d.po_line_no, d.qty, d.accepted_at_dispatch, l.received_qty, l.description, l.uom "
                "from dispatch_note_line d "
                "join po_line l on l.po_no = :p and l.line_no = d.po_line_no where d.note_id = :n order by d.po_line_no"
            ),
            {"p": po_no, "n": n["id"]},
        ).mappings()
        items = []
        in_transit = []
        for r in lines:
            line_no = r["po_line_no"]
            item = {"line_no": line_no, "name": r["description"], "qty": format_qty(r["qty"]), "uom": r["uom"]}
            if version is not None:
                # Prior receipts cannot satisfy a shipment that had yet to leave the supplier.
                start = max(shipment_end.get(line_no, Decimal(0)), min(r["accepted_at_dispatch"], r["received_qty"]))
                shipment_end[line_no] = start + r["qty"]
                if r["received_qty"] < shipment_end[line_no]:
                    in_transit.append(line_no)
            items.append(item)
        out.append(
            {
                "id": n["id"],
                "shipped_on": n["shipped_on"].isoformat(),
                "expected_on": n["expected_on"].isoformat() if n["expected_on"] else None,
                "vehicle": n["vehicle_no"],
                "lr_no": n["lr_no"],
                "invoice_no": n["invoice_no"],
                "source": n["source"],
                "lines": items,
                **({"in_transit_lines": in_transit} if version is not None else {}),
            }
        )
    return sorted(out, key=lambda note: (note["shipped_on"], note["id"]), reverse=True)
