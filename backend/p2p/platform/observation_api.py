"""Read-only records, plant operations and reports."""

from datetime import date
from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session

from p2p.formulas.money import round_money
from p2p.invoices import track
from p2p.platform import observation, permissions, reports, routing
from p2p.platform.reconciliation_api import wire
from p2p.platform.rows import rows
from p2p.receiving.kinds import IS_SERVICE, SERVICE_JOINS
from p2p.receiving.stock import stock_levels

router = APIRouter(prefix="/api", tags=["read-only work"])
Db = Annotated[Session, Depends(routing.tenant_session)]
Track = Annotated[routing.TenantContext, Depends(permissions.require("track.view"))]
Reporting = Annotated[routing.TenantContext, Depends(permissions.require("reports.view"))]
Plant = Annotated[routing.TenantContext, Depends(permissions.require("plant_operations.view"))]
Finance = Annotated[routing.TenantContext, Depends(permissions.require("commitments.view"))]


@router.get("/track/{no}")
def track_document(no: str, db: Db, ctx: Track, activity: bool = False) -> Any:
    reader, kind, number = track.open_document(db, ctx.user_id, no)
    found = reader.chain(kind, number, activity=activity)
    if found is None:
        raise HTTPException(404, "Document not found")
    return wire(found)


@router.get("/track/{no}/document")
def read_document(no: str, db: Db, ctx: Track) -> Any:
    reader, kind, number = track.open_document(db, ctx.user_id, no)
    found = reader.document(kind, number)
    if found is None:
        raise HTTPException(404, "Document not found")
    return wire(found)


@router.get("/track")
def lookup_document(no: str, db: Db, ctx: Track, document: bool = False, activity: bool = False) -> Any:
    """Allow imported document numbers that contain path separators."""
    return read_document(no, db, ctx) if document else track_document(no, db, ctx, activity)


@router.get("/reports/{name}")
def read_report(
    name: str, db: Db, ctx: Reporting, start: date | None = None, end: date | None = None, group: str = "category"
) -> Any:
    return wire(reports.report(db, ctx.user_id, name, start, end, group))


@router.get("/read-only/stock")
def read_plant_stock(db: Db, ctx: Plant) -> Any:
    locations = observation.manager_locations(db, ctx.user_id, "plant_operations.view")
    return wire(
        [
            {
                "item": line.item_name,
                "plant": line.location_name,
                "unit": line.uom,
                "on_hand": line.on_hand,
                "reserved": line.reserved,
                "available": line.available,
                "on_order": line.on_order,
            }
            for location in locations or ()
            for line in stock_levels(db, location=location)
        ]
    )


@router.get("/read-only/inbound")
def read_plant_inbound(db: Db, ctx: Plant) -> Any:
    locations = observation.manager_locations(db, ctx.user_id, "plant_operations.view")
    data = rows(
        db,
        f"""
        select p.no, coalesce(s.trade_name, s.legal_name) as supplier, loc.name as plant,
               l.description as item, l.uom as unit, l.qty - l.received_qty - l.short_closed_qty as remaining,
               coalesce(l.promised_date, l.need_by) as due, p.status
        from po p join po_line l on l.po_no = p.no join supplier s on s.code = p.supplier_code
        left join location loc on loc.code = p.ship_to_location
        {SERVICE_JOINS}
        where p.ship_to_location = any(:locations) and p.sent_at is not null and {track.OPEN_ORDER_STATUS}
          and {track.OPEN_LINE}
          and ({IS_SERVICE}) is not true
        order by due nulls last, p.no, l.line_no
    """,  # noqa: S608 - fixed SQL fragments
        locations=locations or [],
    )
    return wire(data)


@router.get("/read-only/commitments")
def read_commitments(db: Db, ctx: Finance) -> Any:
    reader = track.Reader(db, ctx.user_id)
    data = rows(
        db,
        f"""
        select p.no, coalesce(s.trade_name, s.legal_name) as supplier, loc.name as plant, p.status,
               min(coalesce(l.promised_date, l.need_by)) as due,
               sum(l.taxable * (l.qty - l.received_qty - l.short_closed_qty) / nullif(l.qty, 0)) as amount
        from po p join po_line l on l.po_no = p.no join supplier s on s.code = p.supplier_code
        left join location loc on loc.code = p.ship_to_location
        where {track.OPEN_ORDER_STATUS} and {track.OPEN_LINE}
        group by p.no, supplier, loc.name order by due nulls last, p.no
    """,  # noqa: S608 - fixed SQL fragments
    )
    return wire(
        [
            {**row, "amount": round_money(row["amount"])}
            for row in data
            if reader.has("po", row["no"], "commitments.view")
        ]
    )
