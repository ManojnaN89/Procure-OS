"""Every demand source that is not an ERP file, in one place: a person's manual request, a service or non-stock line, and a
restock run.

A requirement says what sort of need it is, and that decides how the platform meets it:

- `stock`: the store is asked - a material request, the store check, a purchase request for what is short;
- `non_stock`: bought, but never from stock (a licence, a one-off tool);
- `service`: never from stock and never received: the requester confirms it (receiving/kinds.py);
- `replenishment`: raised to bring stock back up to its level; stock never covers it, the order it raises does.

Only a `stock` requirement becomes a material request line (requests/material.py `make_requests`). A `non_stock`, `service`
or `replenishment` requirement is recorded `raised`: the purchase request raised for it is what meets it, so it adds
nothing to the open demand the platform nets, and the store never sees it.

Each requirement carries its `demand_key` explicitly (`<source>:<document>:<line>`), so the same demand can never be
recorded twice, whatever raised it.
"""

from collections import Counter
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal
from typing import Any

from sqlalchemy import text
from sqlalchemy.orm import Session

from p2p.formulas.money import format_qty
from p2p.platform import audit, input_policy, numbering
from p2p.platform.sod import Actor

KINDS = ("stock", "non_stock", "service", "replenishment")
QTY = Decimal("0.0001")


class DemandSourceError(Exception):
    """A demand entry that cannot be recorded (an item that is not in the masters, a line with no quantity)."""


def key(source_kind: str, doc_no: str, line_key: str) -> str:
    """The one business key of a requirement, whatever source raised it: `manual:MR-CKN-2627-00004:RM-06`."""
    return f"{source_kind}:{doc_no}:{line_key}"


# ---- what an item asks of the store ---------------------------------------------------------------

_ITEM_KINDS = """
    select i.code, coalesce(nullif(i.kind, ''), c.kind) as kind, coalesce(i.stocked, c.stocked, false) as stocked
    from item i left join item_category c on c.code = i.category_code
    where i.code = any(:codes)
"""


def item_kinds(db: Session, codes: list[str]) -> dict[str, str]:
    """How each catalogue item is met: `stock`, `non_stock` or `service` (a service item, or an item of a service
    category, is never stocked and never received by the store)."""
    found: dict[str, str] = {}
    for row in db.execute(text(_ITEM_KINDS), {"codes": sorted(set(codes))}).mappings():
        if row["kind"] == "service":
            found[str(row["code"])] = "service"
        elif row["stocked"]:
            found[str(row["code"])] = "stock"
        else:
            found[str(row["code"])] = "non_stock"
    return found


def purchase_refusals(db: Session, codes: list[str]) -> dict[str, str]:
    """Items made in-house go through planning, including older masters that classify them as finished goods."""
    rows = db.execute(
        text("""
            select i.code, i.name from item i left join item_category c on c.code = i.category_code
            where i.code = any(:codes) and (
                i.make_or_buy = 'make' or c.code = 'FGM'
                or regexp_replace(lower(coalesce(i.kind, '')), '[ _-]+', '', 'g') in ('make', 'finishedgood', 'finishedgoods')
                or regexp_replace(lower(coalesce(c.kind, '')), '[ _-]+', '', 'g') in ('make', 'finishedgood', 'finishedgoods')
            )
        """),
        {"codes": codes},
    )
    return {code: f"{name} ({code}) is made in-house. Ask Planning for it." for code, name in rows}


# ---- one requirement -----------------------------------------------------------------------------


def opening(db: Session, actor: Actor, source: str, rows: int = 0) -> int:
    """Record that demand arrived from outside the ERP's files (a person's request, a restock run): a `demand_import`
    row, the same way an ERP file has one, so every requirement says where it came from."""
    return int(
        db.execute(
            text(
                "insert into demand_import (source, files, loaded, already_loaded, rejected, imported_by) "
                "values (:s, '{}', :n, 0, 0, :by) returning id"
            ),
            {"s": source, "n": rows, "by": actor.identity},
        ).scalar_one()
    )


def record(
    db: Session,
    *,
    import_id: int,
    source_kind: str,
    source_doc_no: str,
    line_key: str,
    requirement_kind: str,
    item_code: str,
    qty: Decimal,
    unit: str,
    base_qty: Decimal,
    need_by: date,
    location_code: str,
    department_code: str | None = None,
    basis: str = "gross",
    netted_by_erp: bool = False,
    status: str = "open",
    project_code: str | None = None,
    mrp_run_id: int | None = None,
    mrp_line_no: int | None = None,
    mrp_demand_ref: str | None = None,
) -> int:
    """Write one requirement and return its id. The caller commits."""
    if requirement_kind not in KINDS:
        raise DemandSourceError(f"{requirement_kind} is not a kind of requirement; use one of {', '.join(KINDS)}")
    if qty <= 0:
        raise DemandSourceError("a requirement needs a quantity above zero")
    if requirement_kind != "stock" and status == "open":
        raise DemandSourceError(f"a {requirement_kind} requirement is never covered from stock: record it raised")
    return int(
        db.execute(
            text(
                "insert into material_requirement (source_kind, source_doc_no, line_key, demand_key, requirement_kind, "
                "netted_by_erp, production_order_id, item_code, qty, unit, base_qty, need_by, location_code, "
                "department_code, basis, status, import_id, project_code, mrp_run_id, mrp_line_no, mrp_demand_ref) values (:sk, :doc, :line, :key, :kind, :netted, null, "
                ":item, :qty, :unit, :base, :need, :loc, :dep, :basis, :status, :imp, :project, :run, :mrp_line, :mrp_ref) returning id"
            ),
            {
                "sk": source_kind,
                "doc": source_doc_no,
                "line": line_key,
                "key": key(source_kind, source_doc_no, line_key),
                "kind": requirement_kind,
                "netted": netted_by_erp,
                "item": item_code,
                "qty": qty,
                "unit": unit,
                "base": base_qty,
                "need": need_by,
                "loc": location_code,
                "dep": department_code,
                "basis": basis,
                "status": status,
                "imp": import_id,
                "project": project_code,
                "run": mrp_run_id,
                "mrp_line": mrp_line_no,
                "mrp_ref": mrp_demand_ref,
            },
        ).scalar_one()
    )


# ---- a person's manual request --------------------------------------------------------------------


@dataclass
class ManualLine:
    """One item a person asked for: the catalogue item, the quantity in its own purchase unit, and the same quantity in the
    stock unit."""

    item_code: str
    qty: Decimal
    unit: str
    base_qty: Decimal
    customer_note: str | None = None  # how the requester wrote it, when the words differed from the item
    project_code: str | None = None


@dataclass
class ManualResult:
    """The material request a manual demand made: its number, its lines and the requirements behind them."""

    no: str
    requirement_ids: list[int] = field(default_factory=list)


def manual(
    db: Session,
    actor: Actor,
    *,
    person_code: str,
    department_code: str | None,
    location_code: str,
    need_by: date,
    lines: list[ManualLine],
    source: str,
    today: date,
    cost_centre_code: str | None = None,
    gl_code: str | None = None,
    priority: str = "normal",
    reason: str | None = None,
) -> ManualResult:
    """One material request for what a person asked for, one line per item, each line's requirement recorded `stock` so the
    store is asked. `source` is where it came from, in words ("Manual request from A. Sharma on the Requests screen").
    The cost centre and account it is charged to, its urgency and the person's reason are kept here, so the purchase
    request the store check raises for the shortfall carries them. The caller commits and then runs the store check, which
    is a proposal until a storekeeper confirms it. Each input line keeps its rounded stock quantity for origin links."""
    if not lines:
        raise DemandSourceError("a manual request needs at least one item")
    kinds = item_kinds(db, [line.item_code for line in lines])
    unknown = [line.item_code for line in lines if line.item_code not in kinds]
    if unknown:
        raise DemandSourceError(f"no such item: {', '.join(sorted(set(unknown)))}")
    not_stock = [line.item_code for line in lines if kinds[line.item_code] != "stock"]
    if not_stock:
        raise DemandSourceError(
            f"{', '.join(sorted(set(not_stock)))} is not a stock item: it is never asked of the store"
        )
    policy = input_policy.load(db)
    base = {
        code: (unit, attributes)
        for code, unit, attributes in db.execute(
            text("select code, base_uom, attributes from item where code = any(:c)"),
            {"c": [line.item_code for line in lines]},
        )
    }
    try:
        policy.need_by(need_by, today)
        for line in lines:
            unit, attrs = base[line.item_code]
            policy.quantity(
                line.qty, line.unit, f"Quantity of {line.item_code}", attributes=attrs if line.unit == unit else None
            )
            line.base_qty = policy.stock_quantity(line.base_qty, unit, f"Stock quantity of {line.item_code}", attrs)
    except ValueError as exc:
        raise DemandSourceError(str(exc)) from None
    import_id = opening(db, actor, source, rows=len(lines))
    no = numbering.next_number(db, "material_request", today, location_code=location_code)
    db.execute(
        text(
            "insert into material_request (no, production_order_id, order_no, product_code, location_code, need_by, "
            "created_by, source_kind, department_code, requested_by, cost_centre_code, gl_code, priority, reason) "
            "values (:no, null, :no, null, :loc, :need, :by, 'manual', :dep, :who, :cc, :gl, :prio, :why)"
        ),
        {
            "no": no,
            "loc": location_code,
            "need": need_by,
            "by": actor.identity,
            "dep": department_code,
            "who": person_code,
            "cc": cost_centre_code,
            "gl": gl_code,
            "prio": priority,
            "why": reason,
        },
    )
    result = ManualResult(no)
    item_counts = Counter(line.item_code for line in lines)
    for n, line in enumerate(lines, start=1):
        unit, _ = base[line.item_code]
        result.requirement_ids.append(
            record(
                db,
                import_id=import_id,
                source_kind="manual",
                source_doc_no=no,
                line_key=line.item_code if item_counts[line.item_code] == 1 else f"{line.item_code}/{n}",
                project_code=line.project_code,
                requirement_kind="stock",
                item_code=line.item_code,
                qty=line.qty.quantize(QTY),
                unit=line.unit,
                base_qty=line.base_qty,
                need_by=need_by,
                location_code=location_code,
                department_code=department_code,
            )
        )
        db.execute(
            text(
                "insert into material_request_line (mr_no, line_no, requirement_id, item_code, location_code, uom, "
                "need_qty, need_by, project_code) values (:no, :n, :req, :item, :loc, :uom, :qty, :need, :project)"
            ),
            {
                "no": no,
                "n": n,
                "req": result.requirement_ids[-1],
                "item": line.item_code,
                "loc": location_code,
                "uom": unit,
                "qty": line.base_qty,
                "need": need_by,
                "project": line.project_code,
            },
        )
    audit.record(
        db,
        actor,
        "material_request.create",
        "material_request",
        no,
        after={
            "source": "manual",
            "requester": person_code,
            "location": location_code,
            "need_by": need_by.isoformat(),
            "lines": [f"{line.item_code} {format_qty(line.qty)} {line.unit}" for line in lines],
            "projects": [line.project_code for line in lines],
            "from": source,
        },
    )
    return result


# ---- a restock run --------------------------------------------------------------------------------


def replenishment(
    db: Session, actor: Actor, *, run_id: str, as_of: date, request_no: str, lines: list[dict[str, Any]]
) -> list[int]:
    """Record the requirements a restock run's draft request answers, `replenishment` and `raised`: stock never covers
    them and the order is what meets them, so they add nothing to the open demand the platform nets. `lines` are the draft
    request's lines as written: item code, the quantity to buy back in the stock unit, need-by, place and department. The
    caller commits."""
    if not lines:
        return []
    units = {
        str(r[0]): str(r[1])
        for r in db.execute(
            text("select code, base_uom from item where code = any(:c)"), {"c": [str(x["item_code"]) for x in lines]}
        )
    }
    import_id = opening(
        db, actor, f"Automatic replenishment {run_id} at {as_of.isoformat()} on {request_no}", len(lines)
    )
    ids: list[int] = []
    for line in lines:
        item = str(line["item_code"])
        if item not in units:
            raise DemandSourceError(f"no such item: {item}")
        ids.append(
            record(
                db,
                import_id=import_id,
                source_kind="replenishment",
                source_doc_no=request_no,
                line_key=item,
                requirement_kind="replenishment",
                item_code=item,
                qty=Decimal(line["qty"]).quantize(QTY),
                unit=units[item],
                base_qty=Decimal(line["qty"]).quantize(QTY),
                need_by=line["need_by"],
                location_code=str(line["location_code"]),
                department_code=line.get("department_code"),
                status="raised",
            )
        )
    return ids
