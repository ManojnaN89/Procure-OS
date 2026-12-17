"""The ERP's open orders, kept here as the acknowledged orders they are.

MRP counts incoming supply from an acknowledged order whose line is promised, so an order the plant's ERP holds — and the
supplier has confirmed — has to exist in `po`/`po_line`, or the netting would plan to buy goods already on their way.

A row carries one line. The header is the ERP's own order number; every line of that order goes in under it. What the
platform's own orders have and an ERP order has not is filled as follows, and no figure is invented:

* `po_line.request_no` / `request_line_no` are NOT NULL and there is no request behind an ERP order: the ERP's order
  number stands where a request number would, with the line number beside it, and `source_ref` says where it came from.
* `source` is `direct`: the one value for an order bought without a contract or an award in this system.
* GST is the item's rate on the day the goods are promised, split between the supplier's state and the delivery place by
  `formulas/orders.py`; the totals are the sum of the lines through `order_totals`. An item with no rate on that day, or a
  supplier or place whose state is unknown, refuses the order instead of guessing.
* `buyer`, `gl_code`, the request, the RFQ and the approval columns stay null: nobody here made the order, approved it,
  or chose what it charges to.
"""

from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal, InvalidOperation
from typing import Any

from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from p2p.erp import external_ref, uom
from p2p.formulas.calendar import business_today
from p2p.formulas.gst import Registration
from p2p.formulas.money import to_decimal
from p2p.formulas.orders import LineAmounts, current_gst_rate, line_amounts, order_totals
from p2p.orders import versions
from p2p.orders.service import place_of_supply
from p2p.platform import audit, numbering
from p2p.platform.sod import Actor

SOURCE_REF = "erp:simulated"
MADE_BY = "erp:simulated"
ACKNOWLEDGED = ("acknowledged", "part_received")
QTY = Decimal("0.0001")
NOTE = "the ERP sent this acknowledged order"


class MissingTaxRate(ValueError):
    """The platform needs an item GST rate before it can book this order."""


@dataclass
class OrderCounts:
    """Every row the ERP sent, in order: loaded (a new order), updated (an order with that number is already here) or
    rejected with the reason."""

    rows: list[tuple[str, str, str | None]] = field(default_factory=list)
    missing_tax: set[str] = field(default_factory=set)

    @property
    def loaded(self) -> int:
        return sum(1 for _, outcome, _ in self.rows if outcome == "loaded")

    @property
    def updated(self) -> int:
        return sum(1 for _, outcome, _ in self.rows if outcome == "updated")

    @property
    def rejected(self) -> list[tuple[str, str]]:
        return [(key, reason or "") for key, outcome, reason in self.rows if outcome == "rejected"]

    @property
    def counts(self) -> dict[str, int]:
        return {"loaded": self.loaded, "updated": self.updated, "rejected": len(self.rejected)}


@dataclass(frozen=True)
class _Item:
    code: str
    name: str
    base_uom: str | None
    rate_before: Decimal | None
    rate_after: Decimal | None
    rate_change: date | None


@dataclass(frozen=True)
class _Supplier:
    code: str
    gstin: str | None
    state_code: str | None
    gst_reg_type: str | None
    payment_terms_code: str | None


@dataclass(frozen=True)
class _Line:
    item: _Item
    qty: Decimal
    price: Decimal
    uom: str | None
    promised: date | None
    base_qty: Decimal


def record(
    db: Session,
    actor: Actor,
    rows: list[dict[str, Any]],
    *,
    system: str = external_ref.DEFAULT_SYSTEM,
    native_lines: bool = False,
) -> OrderCounts:
    """Write the ERP's acknowledged orders. Commits; returns what it did and every row it refused, with the reason."""
    counts = OrderCounts()
    orders: dict[str, list[dict[str, Any]]] = {}
    for index, row in enumerate(rows, start=2):
        key = _text(row, "po_no") or f"row {index}"
        try:
            _check(db, row)
        except ValueError as exc:
            counts.rows.append((key, "rejected", str(exc)))
            continue
        orders.setdefault(_text(row, "po_no"), []).append(row)

    for po_no, lines in orders.items():
        # the ERP's own number may already be ours (an order posted from here comes back with the number it was given)
        linked = external_ref.resolve(db, "po", system, po_no)
        ours = linked or po_no
        if _exists(db, ours):
            if native_lines and linked is None:
                counts.rows.extend(
                    (po_no, "rejected", "link this ERP order to the existing platform order first") for _ in lines
                )
                continue
            counts.rows.extend(
                (po_no, "updated", "an order with this number is already here; nothing was changed") for _ in lines
            )
            continue
        try:
            _write(db, actor, ours, lines, system, native_lines=native_lines)
            external_ref.remember(
                db, actor, entity="po", system=system, external_key=po_no, internal_id=ours, label=po_no
            )
            db.commit()
        except (ValueError, SQLAlchemyError) as exc:
            db.rollback()
            if isinstance(exc, MissingTaxRate):
                counts.missing_tax.add(po_no)
            reason = str(exc) if isinstance(exc, ValueError) else f"the database refused the order: {exc}"
            counts.rows.extend((po_no, "rejected", reason) for _ in lines)
            continue
        counts.rows.extend((po_no, "loaded", None) for _ in lines)
    return counts


# ---- reading one row --------------------------------------------------------------------------------------------


def _text(row: dict[str, Any], name: str) -> str:
    return str(row.get(name) or "").strip()


def _quantity(value: str, name: str) -> Decimal:
    try:
        number = to_decimal(value).quantize(QTY)
    except (InvalidOperation, ValueError):
        raise ValueError(f"{name} '{value}' is not a number") from None
    if not number.is_finite():
        raise ValueError(f"{name} '{value}' is not a number")
    return number


def _day(value: str, name: str) -> date | None:
    if not value:
        return None
    try:
        return date.fromisoformat(value)
    except ValueError:
        raise ValueError(f"{name} '{value}' is not a date") from None


def _item(db: Session, code: str) -> _Item | None:
    found = (
        db.execute(
            text(
                "select code, name, base_uom, gst_rate_before, gst_rate_after, gst_rate_change_date "
                "from item where code = :c"
            ),
            {"c": code},
        )
        .mappings()
        .first()
    )
    if found is None:
        return None
    return _Item(
        code=str(found["code"]),
        name=str(found["name"] or found["code"]),
        base_uom=found["base_uom"],
        rate_before=Decimal(found["gst_rate_before"]) if found["gst_rate_before"] is not None else None,
        rate_after=Decimal(found["gst_rate_after"]) if found["gst_rate_after"] is not None else None,
        rate_change=found["gst_rate_change_date"],
    )


def _supplier(db: Session, code: str) -> _Supplier | None:
    found = (
        db.execute(
            text("select code, gstin, state_code, gst_reg_type, payment_terms_code from supplier where code = :c"),
            {"c": code},
        )
        .mappings()
        .first()
    )
    if found is None:
        return None
    return _Supplier(
        code=str(found["code"]),
        gstin=found["gstin"],
        state_code=found["state_code"],
        gst_reg_type=found["gst_reg_type"],
        payment_terms_code=found["payment_terms_code"],
    )


def _line(db: Session, row: dict[str, Any]) -> _Line:
    """One row as a line of an order, checked against the supplier, the place and the item it names.

    A unit other than the item's own is converted with the item's factor (`erp/uom.py`), so `qty` keeps the ERP's unit and
    `base_qty` ours; a pair with no factor refuses the row with the reason that names it."""
    item_code = _text(row, "item_code")
    if not item_code:
        raise ValueError("item_code is missing")
    item = _item(db, item_code)
    if item is None:
        raise ValueError(f"{item_code} is not an item")
    qty = _quantity(_text(row, "qty"), "qty")
    if qty <= 0:
        raise ValueError("qty must be above zero")
    price = _quantity(_text(row, "price"), "price")
    if price <= 0:
        raise ValueError("price must be above zero")
    uom_sent = _text(row, "uom") or item.base_uom
    base_qty = qty
    if uom_sent and item.base_uom and uom_sent != item.base_uom:
        try:
            base_qty = uom.convert(db, item_code, qty, uom_sent, item.base_uom)
        except uom.UomError as exc:
            raise ValueError(str(exc)) from None
    return _Line(item, qty, price, uom_sent, _day(_text(row, "promised_date"), "promised_date"), base_qty)


def _check(db: Session, row: dict[str, Any]) -> None:
    if not _text(row, "po_no"):
        raise ValueError("po_no is missing")
    supplier = _text(row, "supplier_code")
    if not supplier:
        raise ValueError("supplier_code is missing")
    if _supplier(db, supplier) is None:
        raise ValueError(f"there is no supplier {supplier}")
    location = _text(row, "location_code")
    if not location:
        raise ValueError("location_code is missing")
    if db.execute(text("select 1 from location where code = :c"), {"c": location}).first() is None:
        raise ValueError(f"there is no place {location}")
    status = _text(row, "status") or "acknowledged"
    if status not in ACKNOWLEDGED:
        raise ValueError(
            f"status '{status}' must be acknowledged: only an order the supplier has confirmed is incoming supply"
        )
    _line(db, row)


# ---- writing one order ------------------------------------------------------------------------------------------


def _exists(db: Session, po_no: str) -> bool:
    return db.execute(text("select 1 from po where no = :n"), {"n": po_no}).first() is not None


def _write(
    db: Session, actor: Actor, po_no: str, rows: list[dict[str, Any]], system: str, *, native_lines: bool = False
) -> None:
    """One acknowledged order: the ERP's number, its supplier and delivery place, its lines and their tax."""
    supplier = _supplier(db, _text(rows[0], "supplier_code"))
    location = _text(rows[0], "location_code")
    if supplier is None:
        raise ValueError(f"there is no supplier {_text(rows[0], 'supplier_code')}")
    for row in rows[1:]:
        if (_text(row, "supplier_code"), _text(row, "location_code")) != (supplier.code, location):
            raise ValueError(f"{po_no}: every line of one order names the same supplier and delivery place")

    buyer_gstin, supply_state = place_of_supply(db, location)
    supplier_state = supplier.state_code or (str(supplier.gstin)[:2] if supplier.gstin else None)
    if not supplier_state or not supply_state:
        raise ValueError(
            f"{supplier.code}: the state of the supplier or of the delivery place is unknown, "
            "so the GST cannot be split"
        )
    try:
        registration = Registration(supplier.gst_reg_type or "regular")
    except ValueError:
        raise ValueError(
            f"{supplier.code}: the GST registration '{supplier.gst_reg_type}' is not one this platform knows"
        ) from None

    today = business_today()
    lines = [_line(db, row) for row in rows]
    odoo = system.startswith("erp:odoo:")
    sap = system.startswith("sap:")
    # Odoo, SAP and Dynamics keep the line identities their receipts refer to.
    if odoo or native_lines:
        line_numbers = [int(row["source_line"]) for row in rows]
    elif sap:
        line_numbers = [external_ref.sap_po_line_number(row.get("po_line_no")) for row in rows]
    else:
        line_numbers = list(range(1, len(rows) + 1))
    if len(set(line_numbers)) != len(line_numbers):
        raise ValueError("The ERP order repeats a purchase order item number.")
    source = system if odoo or sap or native_lines else SOURCE_REF
    amounts: list[LineAmounts] = []
    rates: list[Decimal] = []
    for line in lines:
        on = line.promised or today
        rate = current_gst_rate(line.item.rate_before, line.item.rate_after, line.item.rate_change, on)
        if rate is None:
            raise MissingTaxRate(
                f"{line.item.code} has no GST rate on {on.isoformat()}, so the order cannot be taxed; "
                "set the item's rate on the master first"
            )
        rates.append(rate)
        amounts.append(line_amounts(line.qty, line.price, rate, supplier_state, supply_state, registration))
    totals = order_totals(amounts)

    db.execute(
        text(
            "insert into po (no, po_type, supplier_code, supplier_gstin, buyer_gstin, ship_to_location, "
            "payment_terms_code, taxable, cgst, sgst, igst, total, status, sent_at, acknowledged_at, "
            "acknowledged_version, ack_note) values (:no, 'standard', :sup, :sg, :bg, :loc, :terms, :taxable, "
            ":cgst, :sgst, :igst, :total, 'acknowledged', now(), now(), 1, :note)"
        ),
        {
            "no": po_no,
            "sup": supplier.code,
            "sg": supplier.gstin,
            "bg": buyer_gstin,
            "loc": location,
            "terms": supplier.payment_terms_code,
            "taxable": totals.taxable,
            "cgst": totals.cgst,
            "sgst": totals.sgst,
            "igst": totals.igst,
            "total": totals.total,
            "note": NOTE,
        },
    )
    for line_no, line, rate, amount in zip(line_numbers, lines, rates, amounts, strict=True):
        db.execute(
            text(
                "insert into po_line (po_no, line_no, request_no, request_line_no, item_code, description, qty, uom, "
                "base_qty, unit_price, gst_rate, taxable, cgst, sgst, igst, promised_date, source, source_ref) "
                "values (:po, :n, :req, :rl, :item, :d, :q, :u, :bq, :p, :g, :tx, :cg, :sg, :ig, :promised, "
                "'direct', :ref)"
            ),
            {
                "po": po_no,
                "n": line_no,
                "req": po_no,
                "rl": line_no,
                "item": line.item.code,
                "d": line.item.name,
                "q": line.qty,
                "u": line.uom,
                "bq": line.base_qty,
                "p": line.price,
                "g": rate,
                "tx": amount.taxable,
                "cg": amount.cgst,
                "sg": amount.sgst,
                "ig": amount.igst,
                "promised": line.promised,
                "ref": source,
            },
        )
        # the line's one source, under the ERP's order number where a request number would be (as the line itself)
        db.execute(
            text(
                "insert into po_line_source (po_no, po_line_no, request_no, request_line_no, qty, need_by, source_ref) "
                "values (:po, :n, :po, :n, :q, :need, :ref)"
            ),
            {"po": po_no, "n": line_no, "q": line.qty, "need": line.promised, "ref": source},
        )
    # the order's version, so its document and history read like any other order's
    versions.record(db, po_no, made_by=system if odoo or native_lines else MADE_BY, reason=NOTE)
    # the platform's own series never issues the ERP's number again
    numbering.keep_above(db, "po", po_no)
    audit.record(
        db, actor, "erp.open_order", "po", po_no,
        after={
            "supplier": supplier.code,
            "ship_to": location,
            "lines": len(lines),
            "qty": str(sum((line.qty for line in lines), Decimal(0))),
            "promised": [line.promised.isoformat() if line.promised else None for line in lines],
            "taxable": str(totals.taxable),
            "tax": str(totals.cgst + totals.sgst + totals.igst),
            "total": str(totals.total),
            "status": "acknowledged",
            "source": source,
        },
        reason=NOTE,
    )  # fmt: skip


def record_odoo(db: Session, actor: Actor, rows: list[dict[str, Any]], *, system: str) -> list[tuple[str, str | None]]:
    """Reconcile one complete Odoo order, using its original line identities for receipt imports."""
    number = _text(rows[0], "po_no")
    local = external_ref.resolve(db, "po", system, number)
    origin = _text(rows[0], "platform_po_no")
    if origin:
        confirmed = db.execute(
            text(
                "select 1 from erp_posting where system = :s and document_no = :p and version = :v "
                "and erp_document_no = :n and status = 'posted'"
            ),
            {"s": system, "p": origin, "v": rows[0].get("platform_version"), "n": number},
        ).scalar()
        if local != origin or not confirmed:
            raise ValueError("finish the platform posting before accepting its Odoo mirror")
        if any(row.get("mirror_matches") is not True for row in rows):
            raise ValueError("the Odoo mirror differs from the posted platform order; review it in Purchase")
        return [("unchanged", None) for _ in rows]

    if not number or (local is None and _exists(db, number)):
        raise ValueError("the Odoo order needs a distinct external reference")
    if len({_text(row, "item_code") for row in rows}) != len(rows):
        raise ValueError("Odoo has several lines for one item; the source lines cannot be reconciled")
    source_lines = [int(row.get("source_line") or 0) for row in rows]
    if min(source_lines) <= 0 or len(set(source_lines)) != len(rows):
        raise ValueError("the Odoo order has a missing or duplicate line reference")
    received, ordered = [], []
    for row in rows:
        qty = _quantity(_text(row, "ordered_qty"), "ordered quantity")
        got = _quantity(_text(row, "received_qty"), "received quantity")
        left = _quantity(_text(row, "qty"), "remaining quantity")
        status = _text(row, "status")
        expected = "closed" if not left else "part_received" if got else "acknowledged"
        if got < 0 or left < 0 or qty != left + got or status not in {expected, "cancelled"}:
            raise ValueError("the Odoo ordered, received and remaining quantities disagree")
        received.append(got)
        canonical = {**row, "qty": str(qty), "status": "acknowledged"}
        _check(db, canonical)
        ordered.append(canonical)
    cancelled = all(row["status"] == "cancelled" for row in rows)
    if any(row["status"] == "cancelled" for row in rows) and not cancelled:
        raise ValueError("Odoo reported cancellation for only part of the order")
    if local is None and cancelled and not any(received):
        return [("unchanged", None) for _ in rows]

    created = local is None
    if local is None:
        local = number
        _write(db, actor, local, ordered, system)
        external_ref.remember(db, actor, entity="po", system=system, external_key=number, internal_id=local)
    header = db.execute(
        text("select supplier_code, ship_to_location, status from po where no = :p for update"), {"p": local}
    ).one()
    stored = {
        line.line_no: line
        for line in db.execute(
            text(
                "select line_no, item_code, qty, uom, unit_price, promised_date, source_ref, received_qty, status "
                "from po_line where po_no = :p for update"
            ),
            {"p": local},
        )
    }
    if set(stored) != set(source_lines) or any(line.source_ref != system for line in stored.values()):
        raise ValueError("the Odoo source lines differ from the existing order; reconcile them before retrying")
    for row, line_id in zip(ordered, source_lines, strict=True):
        new = _line(db, row)
        old = stored[line_id]
        if tuple(header[:2]) != (_text(row, "supplier_code"), _text(row, "location_code")) or (
            old.item_code,
            old.qty,
            old.uom,
            old.unit_price,
            old.promised_date,
        ) != (new.item.code, new.qty, new.uom, new.price, new.promised):
            raise ValueError("the acknowledged Odoo order differs from its baseline; reconcile it before retrying")
    if any(stored[line_id].received_qty != qty for line_id, qty in zip(source_lines, received, strict=True)):
        return [
            ("rejected", "apply the Odoo receipts or reversals before accepting the remaining supply") for _ in rows
        ]
    if cancelled and header.status != "cancelled":
        if any(received):
            raise ValueError("the Odoo order has receipts; review its cancellation before closing the balance")
        db.execute(text("update po_line set status = 'cancelled' where po_no = :p"), {"p": local})
        db.execute(text("update po set status = 'cancelled' where no = :p"), {"p": local})
        audit.record(
            db, actor, "erp.open_order_cancel", "po", local,
            before={"status": header.status}, after={"status": "cancelled", "source": system},
            reason="Odoo explicitly cancelled the ERP-owned order",
        )  # fmt: skip
        return [("updated", None) for _ in rows]
    if not cancelled and header.status == "cancelled":
        raise ValueError("the Odoo order reopened after cancellation; review it before restoring supply")
    return [("loaded" if created else "unchanged", None) for _ in rows]
