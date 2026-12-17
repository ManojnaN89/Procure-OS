"""Changing demand in the app instead of sending the file again: an open production order's quantity or need-by, a sales
order line's, and a material request line's.

A production order or a sales order line is changed the way a re-sent file changes it: the changed row is written as our
template and loaded through the demand import (`demand.import_demand`, rule Q21), so what is cut, released, bought
again, or put to the buyer as a case is exactly what the same row in a file would do. An order's components move with
it in proportion (the ERP's own explosion, scaled), so more of the order buys only the difference and less of it cuts.
A material request line is changed the way the Cancel on the Material requests screen changes one: a manual change
through the same `Applier`. Either way the store check runs again for the item-places that now need more or earlier.

What the ERP sends stays the ERP's: with an ERP, its production orders, sales orders and the lines it exploded are
changed there, not here.
"""

import csv
from datetime import date
from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any

from sqlalchemy import text
from sqlalchemy.orm import Session

from p2p.formulas import demand_change as rules
from p2p.formulas.money import format_qty
from p2p.formulas.quantities import whole_numbers_only
from p2p.mrp.quantities import round_up
from p2p.platform import audit, erp_mode, tenants
from p2p.platform.sod import Actor
from p2p.requests import demand, demand_changes, material, reservation
from p2p.requests.demand_files import KINDS

QTY = Decimal("0.0001")
ERP_KINDS = ("production_order", "erp_pr", "sales_order")


class DemandEditError(Exception):
    """A change that is refused, with the HTTP status that says why (404 none, 409 not now or the ERP's, 422 wrong)."""

    def __init__(self, message: str, status: int = 422) -> None:
        super().__init__(message)
        self.status = status


def _why(reason: str) -> str:
    why = (reason or "").strip()
    if not why:
        raise DemandEditError("Say why the quantity or date changes.")
    return why


def _qty(value: Any, *, allow_zero: bool = True) -> Decimal:
    try:
        qty = Decimal(str(value)).quantize(QTY)
    except ArithmeticError:
        raise DemandEditError("Enter the quantity as a number.") from None
    if qty < 0 or (qty == 0 and not allow_zero) or not qty.is_finite():
        raise DemandEditError("Enter a quantity above zero, or cancel instead.")
    return qty


def _name(db: Session, actor: Actor) -> str:
    found = db.execute(
        text("select display_name from user_profile where user_id = :u"),
        {"u": int(actor.id) if actor.id.isdigit() else -1},
    ).scalar()
    return str(found or actor.identity)


def _tenant(db: Session, tenant: str | None) -> str | None:
    return tenant or tenants.slug_of(str(db.get_bind().engine.url.database or ""))


# ---- production orders and sales orders: the import's own path ------------------------------------------


def erp_reason(db: Session, kind: str, source: str | None = "erp") -> str | None:
    """Why the ERP's document cannot be changed here, or None. A production order made here from a sales order is ours."""
    if not erp_mode.has_erp(db) or source != "erp":
        return None
    what = "production orders" if kind == "production_order" else "sales orders"
    return f"The ERP sends the {what}: change it there, and the next import brings the change here."


def _write(folder: Path, kind: str, rows: list[dict[str, Any]]) -> None:
    columns = [c for c, _ in KINDS[kind].columns]
    with (folder / f"{kind}.csv").open("w", encoding="utf-8", newline="") as out:
        writer = csv.DictWriter(out, fieldnames=columns, extrasaction="ignore")
        writer.writeheader()
        for row in rows:
            writer.writerow({c: _cell(row.get(c)) for c in columns})


def _cell(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, Decimal):
        return format(value.normalize(), "f")
    if isinstance(value, date):
        return value.isoformat()
    return str(value)


def _load(
    db: Session, actor: Actor, tenant: str | None, files: dict[str, list[dict[str, Any]]], label: str
) -> demand.DemandReport:
    """Check the rows as a file, then load them: nothing is written when any row is refused."""
    with TemporaryDirectory() as tmp:
        folder = Path(tmp)
        for kind, rows in files.items():
            _write(folder, kind, rows)
        source = f"{label} edited in the app by {_name(db, actor)}"
        checked = demand.import_demand(db, folder, actor=actor, dry_run=True, tenant=tenant, source_name=source)
        if checked.rejected:
            raise DemandEditError(" ".join(dict.fromkeys(p.reason for p in checked.rejected)))
        if not checked.rows_changed:
            raise DemandEditError("Nothing changed: enter another quantity or date.")
        db.rollback()
        return demand.import_demand(db, folder, actor=actor, tenant=tenant, source_name=source)


def _scaled(db: Session, order_id: int, old_qty: Decimal, new_qty: Decimal, old_need_by: date) -> list[dict[str, Any]]:
    """The order's components at the new quantity: each in proportion, whole pieces rounded up."""
    rows = db.execute(
        text(
            "select r.item_code, r.qty, r.unit, r.need_by, i.attributes from material_requirement r "
            "join item i on i.code = r.item_code where r.production_order_id = :o and r.status <> 'cancelled' "
            "and r.source_kind = 'production_order' order by r.id"
        ),
        {"o": order_id},
    ).mappings()
    out = []
    for r in rows:
        qty = (Decimal(r["qty"]) * new_qty / old_qty).quantize(QTY, rounding=ROUND_HALF_UP)
        qty = round_up(qty, whole_numbers_only(r["unit"], r["attributes"]))
        # a line due with the order moves with the order's header; a line with its own date keeps it
        out.append({**dict(r), "qty": qty, "need_by": None if r["need_by"] == old_need_by else r["need_by"]})
    return out


def edit_production_order(
    db: Session,
    actor: Actor,
    order_no: str,
    *,
    qty: Any = None,
    need_by: date | None = None,
    cancel: bool = False,
    reason: str,
    tenant: str | None = None,
) -> dict[str, Any]:
    """A new quantity or need-by for an open production order, or its cancel (a quantity of zero cancels). Commits."""
    why = _why(reason)
    order = db.execute(text("select * from production_order where order_no = :n"), {"n": order_no}).mappings().first()
    if order is None:
        raise DemandEditError(f"There is no production order {order_no}.", 404)
    if blocked := erp_reason(db, "production_order", order["source"]):
        raise DemandEditError(blocked, 409)
    if order["status"] != "open":
        raise DemandEditError(f"{order_no} is {order['status']}: only an open order changes.", 409)
    new_qty = Decimal(order["qty"]) if qty is None else _qty(qty)
    cancel = cancel or new_qty == 0
    new_need = need_by or order["need_by"]
    header = {**dict(order), "qty": Decimal(order["qty"]) if cancel else new_qty, "need_by": new_need,
              "status": "cancelled" if cancel else ""}  # fmt: skip
    files: dict[str, list[dict[str, Any]]] = {"production_order": [header]}
    if not cancel and new_qty != order["qty"]:
        lines = _scaled(db, int(order["id"]), Decimal(order["qty"]), new_qty, order["need_by"])
        if lines:
            files["production_order_line"] = [{**ln, "order_no": order_no} for ln in lines]
    tenant = _tenant(db, tenant)
    report = _load(db, actor, tenant, files, order_no)
    after = {"qty": format_qty(new_qty), "need_by": new_need.isoformat(), "status": "cancelled" if cancel else "open"}
    audit.record(
        db, actor, "production_order.edit", "production_order", order_no,
        before={"qty": format_qty(order["qty"]), "need_by": order["need_by"].isoformat(), "status": order["status"]},
        after={**after, "import_id": report.import_id}, reason=why,
    )  # fmt: skip
    db.commit()
    return _answer(order_no, after, report)


def edit_sales_order(
    db: Session,
    actor: Actor,
    order_no: str,
    product_code: str,
    *,
    qty: Any = None,
    need_by: date | None = None,
    cancel: bool = False,
    reason: str,
    tenant: str | None = None,
) -> dict[str, Any]:
    """A new quantity or need date for an open sales order line, or its cancel (a quantity of zero cancels). Commits."""
    why = _why(reason)
    row = (
        db.execute(
            text("select * from product_demand where kind = 'sales_order' and doc_no = :n and product_code = :p"),
            {"n": order_no, "p": product_code},
        )
        .mappings()
        .first()
    )
    if row is None:
        raise DemandEditError(f"There is no sales order {order_no} for {product_code}.", 404)
    if blocked := erp_reason(db, "sales_order"):
        raise DemandEditError(blocked, 409)
    if (row["status"] or "") == "cancelled":
        raise DemandEditError(f"{order_no} {product_code} is cancelled: only an open line changes.", 409)
    new_qty = Decimal(row["qty"]) if qty is None else _qty(qty)
    cancel = cancel or new_qty == 0
    new_need = need_by or row["need_by"]
    line = {"order_no": order_no, "customer": row["customer"], "product_code": product_code,
            "location_code": row["location_code"],
            "qty": Decimal(row["qty"]) if cancel else new_qty, "need_date": new_need,
            "status": "cancelled" if cancel else row["status"]}  # fmt: skip
    report = _load(db, actor, _tenant(db, tenant), {"sales_order": [line]}, f"{order_no} {product_code}")
    after = {"qty": format_qty(new_qty), "need_by": new_need.isoformat() if new_need else None,
             "status": "cancelled" if cancel else "open"}  # fmt: skip
    audit.record(
        db, actor, "sales_order.edit", "product_demand", f"{order_no} {product_code}",
        before={"qty": format_qty(row["qty"]), "need_by": row["need_by"].isoformat() if row["need_by"] else None,
                "status": row["status"] or "open"},
        after={**after, "import_id": report.import_id}, reason=why,
    )  # fmt: skip
    db.commit()
    return _answer(f"{order_no} {product_code}", after, report)


def open_orders(db: Session) -> dict[str, Any]:
    """The open production orders and sales order lines, each with whether it may be changed here and why not."""
    orders = [
        {
            "order_no": r["order_no"], "product_code": r["product_code"], "qty": format_qty(r["qty"]),
            "need_by": r["need_by"].isoformat(), "location_code": r["location_code"], "source": r["source"],
            "read_only_reason": erp_reason(db, "production_order", r["source"]),
        }
        for r in db.execute(
            text(
                "select order_no, product_code, qty, need_by, location_code, source from production_order "
                "where status = 'open' order by need_by, order_no"
            )
        ).mappings()
    ]  # fmt: skip
    sales_reason = erp_reason(db, "sales_order")
    sales = [
        {
            "order_no": r["doc_no"], "product_code": r["product_code"], "customer": r["customer"],
            "qty": format_qty(r["qty"]), "need_by": r["need_by"].isoformat() if r["need_by"] else None,
            "read_only_reason": sales_reason,
        }
        for r in db.execute(
            text(
                "select doc_no, product_code, customer, qty, need_by from product_demand where kind = 'sales_order' "
                "and coalesce(status, '') <> 'cancelled' order by need_by nulls last, doc_no, product_code"
            )
        ).mappings()
    ]  # fmt: skip
    return {"production_orders": orders, "sales_orders": sales}


def _answer(label: str, after: dict[str, Any], report: demand.DemandReport) -> dict[str, Any]:
    return {
        "document": label,
        **after,
        "import_id": report.import_id,
        "changes": [c.view() for c in report.changes],
        "material_requests": report.material_requests,
        "warnings": [p.reason for p in report.warnings],
    }


# ---- a material request line: the manual change of the Material requests screen -----------------------


def _line(db: Session, mr_no: str, line_no: int) -> dict[str, Any]:
    found = (
        db.execute(
            text(
                "select l.id, l.line_no, l.item_code, l.status, l.need_qty, l.issued_qty, l.need_by, m.status as mr_status, "
                "m.order_no, r.id as requirement_id, r.source_kind, r.mrp_run_id, p.source as order_source "
                "from material_request_line l join material_request m on m.no = l.mr_no "
                "join material_requirement r on r.id = l.requirement_id "
                "left join production_order p on p.id = r.production_order_id "
                "where l.mr_no = :n and l.line_no = :l"
            ),
            {"n": mr_no, "l": line_no},
        )
        .mappings()
        .first()
    )
    if found is None:
        raise DemandEditError(f"{mr_no} has no line {line_no}.", 404)
    return dict(found)


def line_erp_reason(db: Session, ln: dict[str, Any]) -> str | None:
    """A line the ERP's own document holds is changed through that document (with an ERP)."""
    if not erp_mode.has_erp(db):
        return None
    sent = (ln["source_kind"] == "production_order" and ln.get("order_source", "erp") == "erp") or (
        ln["source_kind"] in ("erp_pr", "sales_order") or (ln["source_kind"] == "mrp" and ln["mrp_run_id"] is None)
    )
    return "This line comes from the ERP's document: change it in the ERP." if sent else None


def edit_material_line(
    db: Session,
    actor: Actor,
    mr_no: str,
    line_no: int,
    *,
    qty: Any = None,
    need_by: date | None = None,
    reason: str,
    tenant: str | None = None,
) -> dict[str, Any]:
    """A new quantity (in the stock unit) or need-by for an open line; zero cancels the line. Less cuts and releases as a
    cancel does, more is bought by the store check, which runs again for the item and place. Commits."""
    why = _why(reason)
    ln = _line(db, mr_no, line_no)
    if blocked := line_erp_reason(db, ln):
        raise DemandEditError(blocked, 409)
    if ln["mr_status"] != "open" or ln["status"] != "open":
        raise DemandEditError(
            f"Line {line_no} of {mr_no} is {ln['status'] if ln['mr_status'] == 'open' else ln['mr_status']}: only an open line changes.",
            409,
        )  # noqa: E501
    new_qty = Decimal(ln["need_qty"]) if qty is None else _qty(qty)
    new_need = need_by or ln["need_by"]
    what = [w for w in (rules.qty_change(Decimal(ln["need_qty"]), new_qty),
                        rules.date_change(ln["need_by"], new_need)) if w]  # fmt: skip
    if not what:
        raise DemandEditError("Nothing changed: enter another quantity or date.")
    tenant = _tenant(db, tenant)
    db.execute(text("select pg_advisory_xact_lock(hashtext('store_check'))"))
    req = dict(db.execute(text("select * from material_requirement where id = :r for update"),
                          {"r": ln["requirement_id"]}).mappings().one())  # fmt: skip
    cancel = new_qty == 0
    in_unit = (Decimal(req["qty"]) * new_qty / Decimal(req["base_qty"])).quantize(QTY, rounding=ROUND_HALF_UP)
    new = {**req, "qty": req["qty"] if cancel else in_unit, "base_qty": req["base_qty"] if cancel else new_qty,
           "need_by": new_need, "status": "cancelled" if cancel else req["status"]}  # fmt: skip
    import_id = db.execute(
        text(
            "insert into demand_import (source, files, loaded, already_loaded, rejected, changed, imported_by) "
            "values (:s, '{}', 0, 0, 0, 1, :by) returning id"
        ),
        {"s": f"{mr_no} line {line_no} edited on Material requests by {_name(db, actor)}", "by": actor.identity},
    ).scalar_one()
    applier = demand_changes.Applier(db, tenant, actor, import_id)
    before = {"qty": format_qty(ln["need_qty"]), "need_by": ln["need_by"].isoformat()}
    after = {"qty": format_qty(new_qty), "need_by": new_need.isoformat(), **({"status": "cancelled"} if cancel else {})}
    change = demand_changes.Change(
        kind="manual", doc_no=str(ln["order_no"]), line_key=ln["item_code"], item_code=ln["item_code"],
        location_code=req["location_code"], what=["cancelled"] if cancel else what, before=before, after=after,
        label=f"{mr_no} line {line_no}", pairs=[(req, new)], requirement_id=int(req["id"]),
    )  # fmt: skip
    applier.apply(change)
    audit.record(
        db, actor, "material_request.edit_line", "material_request", mr_no,
        before={"line": line_no, "item": ln["item_code"], **before}, after={"line": line_no, **after}, reason=why,
    )  # fmt: skip
    db.commit()
    applier.finish()
    reservation.stock_rose(db, tenant, sorted(applier.released), why=f"{mr_no} line {line_no} was changed")
    material.check_after(db, tenant, sorted(applier.to_check), why=f"{mr_no} line {line_no} needs more or earlier")
    return {"mr_no": mr_no, "line_no": line_no, **after, **change.view()}
