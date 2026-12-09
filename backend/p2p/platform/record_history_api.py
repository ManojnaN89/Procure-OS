"""The History tab of every record that has one: the endpoint reads the record's timeline (platform/record_history.py)
after the same access check its own read endpoint makes. A record of another company is never found: each company has its
own database and the session comes from the caller's token (platform/routing.py)."""

from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import text
from sqlalchemy.orm import Session

from p2p.approvals.workflow import org_code_of
from p2p.invoices import track
from p2p.platform import payment_api, permissions, record_history, routing
from p2p.platform.permissions import reads, require, require_any
from p2p.platform.request_reads import MINE as REQUEST_MINE
from p2p.platform.request_reads import RequestReader
from p2p.requests import stock_check
from p2p.suppliers import portal_details

router = APIRouter(prefix="/api", tags=["record history"])
Db = Annotated[Session, Depends(routing.tenant_session)]
Ctx = Annotated[routing.TenantContext, Depends(routing.tenant_context)]


def _missing(what: str) -> HTTPException:
    return HTTPException(404, f"{what} not found")


# ---- goods receipt --------------------------------------------------------------------------------------------------


@router.get("/receipts/{no}/timeline", dependencies=[reads("receiving")])
def goods_receipt_history(no: str, db: Db) -> dict[str, list[dict[str, Any]]]:
    """The History tab: one line for each thing that happened to the goods receipt, oldest first."""
    if db.execute(text("select 1 from goods_receipt where no = :n"), {"n": no}).first() is None:
        raise _missing("Goods receipt")
    return {"events": record_history.goods_receipt_timeline(db, no)}


# ---- payment run ----------------------------------------------------------------------------------------------------


@router.get("/payment-runs/{no}/timeline")
def payment_run_history(no: str, db: Db, ctx: Ctx) -> dict[str, list[dict[str, Any]]]:
    """The History tab: one line for each thing that happened to the payment run and its payments, oldest first."""
    payment_api._may_read(db, ctx, no)  # noqa: SLF001 - the same access as the run's own page
    if db.execute(text("select 1 from payment_run where no = :n"), {"n": no}).first() is None:
        raise _missing("Payment run")
    return {"events": record_history.payment_run_timeline(db, no)}


# ---- material request -----------------------------------------------------------------------------------------------


@router.get("/material-requests/{no}/timeline")
def material_request_history(
    no: str,
    db: Db,
    ctx: Annotated[
        routing.TenantContext,
        Depends(require_any("stock.view", "material.manage", "request.view_own", what="see material requests")),
    ],
) -> dict[str, list[dict[str, Any]]]:
    """The History tab of a material request, read by the store or by the person who asked for it."""
    head = (
        db.execute(
            text(
                "select location_code, department_code, requested_by, source_kind from material_request where no = :n"
            ),
            {"n": no},
        )
        .mappings()
        .first()
    )
    if head is None:
        raise _missing("Material request")
    if not permissions.can_any(db, ctx.user_id, "stock.view", "material.manage"):
        me = org_code_of(db, ctx.user_id)
        # the requester's own page (`material_api.my_material_request`) shows only what they asked for by hand
        mine = me is not None and head["requested_by"] == me and head["source_kind"] == "manual"
        if not (
            mine
            and permissions.can(
                db, ctx.user_id, "request.view_own", location=head["location_code"], department=head["department_code"]
            )
        ):
            raise _missing("Material request")
    return {"events": record_history.material_request_timeline(db, no)}


# ---- service entry --------------------------------------------------------------------------------------------------


@router.get("/services/entries/{no}/timeline")
def service_entry_history(
    no: str,
    db: Db,
    ctx: Annotated[
        routing.TenantContext,
        Depends(require_any("request.view_own", *permissions.RECEIVING, what="see a service entry")),
    ],
) -> dict[str, list[dict[str, Any]]]:
    """The History tab of a service entry: the person who confirmed it, or someone who reads receipts. The confirmer
    needs `request.view_own` where the service was ordered, as the record's trail checks it (activity_api)."""
    entry = db.execute(text("select accepted_by from service_entry where no = :n"), {"n": no}).first()
    if entry is None:
        raise _missing("Service entry")
    if not permissions.can_any(db, ctx.user_id, *permissions.RECEIVING):
        me = org_code_of(db, ctx.user_id)
        mine = entry[0] is not None and entry[0] in {me, f"user:{ctx.user_id}"}
        if not (mine and track.Reader(db, ctx.user_id).has("service_entry", no, "request.view_own")):
            raise _missing("Service entry")
    return {"events": record_history.service_entry_timeline(db, no)}


# ---- return to supplier ---------------------------------------------------------------------------------------------


@router.get("/returns/{no}/timeline", dependencies=[reads("receiving")])
def supplier_return_history(no: str, db: Db) -> dict[str, list[dict[str, Any]]]:
    """The History tab: one line for each thing that happened to the return, oldest first."""
    if db.execute(text("select 1 from supplier_return where no = :n"), {"n": no}).first() is None:
        raise _missing("Return")
    return {"events": record_history.supplier_return_timeline(db, no)}


# ---- supplier bank change -------------------------------------------------------------------------------------------


@router.get("/supplier-bank-changes/{candidate_id}/timeline")
def supplier_bank_change_history(
    candidate_id: int,
    db: Db,
    ctx: Annotated[routing.TenantContext, Depends(require("supplier.verify_bank"))],
) -> dict[str, list[dict[str, Any]]]:
    """The History tab of one bank candidate: asked, call-back, made live or rejected. Read by Finance only, as the
    candidate's own review (`portal_details.bank_candidate_review`), with the account number kept out of every reason."""
    portal_details.need_finance(db, ctx.user_id)
    if db.execute(text("select 1 from supplier_bank_candidate where id = :i"), {"i": candidate_id}).first() is None:
        raise _missing("Bank change")
    return {"events": record_history.supplier_bank_change_timeline(db, candidate_id)}


# ---- stock check ----------------------------------------------------------------------------------------------------


@router.get("/store-checks/{no}/timeline")
def stock_check_history(
    no: str,
    db: Db,
    ctx: Annotated[
        routing.TenantContext,
        Depends(require_any("stock.view", "material.manage", "mrp.release", what="see stock checks")),
    ],
) -> dict[str, list[dict[str, Any]]]:
    """The History tab of a stock check, with the same access as the check's own page."""
    head = db.execute(text("select mr_no from stock_check where no = :n"), {"n": no}).first()
    if head is None:
        raise _missing("Stock check")
    if not (
        stock_check.can_plan(db, ctx.user_id, head[0])
        or permissions.can_any(db, ctx.user_id, "stock.view", "material.manage")
    ):
        raise _missing("Stock check")
    return {"events": record_history.stock_check_timeline(db, no)}


# ---- purchase request -----------------------------------------------------------------------------------------------


@router.get("/requests/{no}/timeline", dependencies=[reads("requests")])
@router.get("/requisitions/{no}/timeline", dependencies=[reads("requests")])
def request_history(no: str, db: Db, ctx: Ctx) -> dict[str, list[dict[str, Any]]]:
    """The History tab: one line for each thing that happened to the purchase request, oldest first. Read by whoever
    may open the request itself (`ui_api.get_requisition`)."""
    reader = RequestReader(db, ctx.user_id)
    row = (
        db.execute(
            text(
                f"select r.ship_to_location, r.department_code, {REQUEST_MINE} as mine from request r where r.no = :n"  # noqa: S608 - fixed text
            ),
            {"n": no, "me": reader.me},
        )
        .mappings()
        .first()
    )
    if row is None or not reader.allows(dict(row)):
        raise _missing("Purchase request")
    return {"events": record_history.request_timeline(db, no)}
