"""Reconciliation (plan step 13): the order trace, received not invoiced, supplier statements, bank lines nobody matched,
and small suppliers' invoices against the MSMED Act deadline."""

import json
from datetime import date
from decimal import Decimal
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Form, HTTPException, UploadFile
from fastapi.responses import Response
from sqlalchemy import text
from sqlalchemy.orm import Session

from p2p.formulas.calendar import business_today
from p2p.formulas.fy import financial_year
from p2p.invoices import bank_statement, recon_status, reconciliation, statement_columns, track, vendor_statement
from p2p.invoices.service import InvoiceError
from p2p.masters import importer
from p2p.platform import files, parsing, ratelimit, routing, settings
from p2p.platform.permissions import can_anywhere, need_any, require
from p2p.platform.sod import user

router = APIRouter(prefix="/api", tags=["reconciliation"])
Db = Annotated[Session, Depends(routing.tenant_session)]
Ctx = Annotated[routing.TenantContext, Depends(routing.tenant_context)]
BOOKS = ("invoice.view", "payment.view")


def wire(value: Any) -> Any:
    """Money and quantities as exact text, dates as ISO text."""
    if isinstance(value, Decimal):
        return str(value)
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, dict):
        return {k: wire(v) for k, v in value.items()}
    if isinstance(value, list | tuple):
        return [wire(v) for v in value]
    return value


def _day(value: str | None, field: str) -> date | None:
    if not value:
        return None
    try:
        return date.fromisoformat(value)
    except ValueError:
        raise HTTPException(422, f"{field} must be a date like 2026-11-20") from None


@router.get("/trace/{no}", dependencies=[Depends(require("track.view"))])
def order_trace(no: str, db: Db, ctx: Ctx) -> dict[str, Any]:
    """The stages of this chain that the person may read."""
    reader, kind, number = track.open_document(db, ctx.user_id, no)
    found = reader.chain(kind, number)
    if found is None:
        raise HTTPException(404, f"No document has the number {no}")
    return wire(found)  # type: ignore[no-any-return]


@router.get("/reconciliation/counts")
def counts(db: Db, ctx: Ctx) -> dict[str, int]:
    need_any(db, ctx.user_id, *BOOKS)
    day = business_today()
    checks = reconciliation.received_vs_invoiced(db, day)
    statements = vendor_statement.statements(db)
    result = {
        "grni": sum(bool(row["not_invoiced"]) for row in checks["lines"]),
        "statements": sum(bool(row["amount_differs"] or row["only_theirs"] or row["only_ours"]) for row in statements),
        "msme": len(reconciliation.msme_due(db, day, int(settings.number(db, "msme_warn_days", "7")))),
    }
    if can_anywhere(db, ctx.user_id, "payment.view") or can_anywhere(db, ctx.user_id, "payment.propose"):
        result["bank"] = db.execute(text("select count(*) from bank_statement_line where status = 'open'")).scalar_one()
    return result


@router.get("/reconciliation/received-not-invoiced")
def received_not_invoiced(db: Db, ctx: Ctx, as_of: str | None = None, supplier: str | None = None) -> dict[str, Any]:
    """Per order line, the value received and not invoiced (and invoiced and not received) on a date, with its age."""
    need_any(db, ctx.user_id, *BOOKS)
    return wire(reconciliation.received_vs_invoiced(db, _day(as_of, "as_of") or business_today(), supplier or None))  # type: ignore[no-any-return]


@router.get("/reconciliation/msme")
def msme(db: Db, ctx: Ctx, as_of: str | None = None, within: int | None = None) -> dict[str, Any]:
    """Unpaid invoices of micro and small suppliers past their deadline, or reaching it within the days given."""
    need_any(db, ctx.user_id, *BOOKS)
    days = within if within is not None else int(settings.number(db, "msme_warn_days", "7"))
    if days < 0:
        raise HTTPException(422, "within must be 0 or more days")
    on = _day(as_of, "as_of") or business_today()
    return wire({"as_of": on, "within": days, "invoices": reconciliation.msme_due(db, on, days)})  # type: ignore[no-any-return]


@router.get("/reconciliation/vendor-statements/template")
def statement_template(db: Db, ctx: Ctx) -> Response:
    need_any(db, ctx.user_id, "invoice.book")
    return Response(
        content=("ï»¿" + vendor_statement.TEMPLATE).encode("utf-8"),
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": 'attachment; filename="supplier-statement.csv"'},
    )


@router.get("/reconciliation/vendor-statements")
def list_statements(db: Db, ctx: Ctx, supplier: str | None = None) -> list[dict[str, Any]]:
    need_any(db, ctx.user_id, *BOOKS)
    return wire(vendor_statement.statements(db, supplier or None))  # type: ignore[no-any-return]


@router.get("/reconciliation/vendor-statements/{statement_id}")
def get_statement(statement_id: int, db: Db, ctx: Ctx) -> dict[str, Any]:
    need_any(db, ctx.user_id, *BOOKS)
    found = vendor_statement.statement(db, statement_id)
    if found is None:
        raise HTTPException(404, "Not found")
    return wire({**found, "comparison": _statement_comparison(found["results"])})  # type: ignore[no-any-return]


def _statement_comparison(lines: list[dict[str, Any]]) -> dict[str, Any]:
    """Compare net document movement. The reported opening and closing balances are informational."""
    theirs = ours = Decimal(0)
    matched = imported = 0
    for line in lines:
        kind = line["doc_type"]
        if kind in {"opening", "closing"}:
            continue
        sign = -1 if kind in {"payment", "credit_note", "debit_note"} else 1
        theirs += sign * (line["their_amount"] or Decimal(0))
        ours += sign * (line["our_amount"] or Decimal(0))
        imported += line["row_no"] is not None
        matched += line["outcome"] == "matched"
    return {"theirs": theirs, "ours": ours, "difference": theirs - ours, "matched": matched, "imported": imported}


@router.post("/reconciliation/vendor-statements", dependencies=[ratelimit.limited("upload")])
async def import_statement(
    file: UploadFile,
    db: Db,
    ctx: Annotated[routing.TenantContext, Depends(require("invoice.book"))],
    supplier: str,
    period_from: str | None = None,
    period_to: str | None = None,
) -> dict[str, Any]:
    """A supplier's statement of account (CSV or Excel in the template), matched against our books and kept."""
    data = await file.read(files.MAX_BYTES + 1)
    if len(data) > files.MAX_BYTES:
        raise HTTPException(413, "File is too large")
    try:
        done = vendor_statement.import_statement(
            db, supplier, data, file.filename or "statement.csv", ctx.user_id,
            period_from=_day(period_from, "period_from"), period_to=_day(period_to, "period_to"),
        )  # fmt: skip
    except statement_columns.NeedsMapping as exc:
        raise HTTPException(409, {"needs_mapping": True, "message": str(exc), "proposal": exc.proposal}) from None
    except InvoiceError as exc:
        raise HTTPException(404 if "does not exist" in str(exc) else 422, str(exc)) from None
    except parsing.UnsupportedDocument as exc:  # an Excel file past the size or row limit
        raise HTTPException(422, str(exc)) from None
    return wire({**done, "comparison": _statement_comparison(done["results"])})  # type: ignore[no-any-return]


async def _upload_rows(file: UploadFile) -> list[list[str]]:
    data = await file.read(files.MAX_BYTES + 1)
    if len(data) > files.MAX_BYTES:
        raise HTTPException(413, "File is too large")
    try:
        return statement_columns.read_rows(data, file.filename or "statement.csv")
    except (InvoiceError, parsing.UnsupportedDocument) as exc:
        raise HTTPException(422, str(exc)) from None


async def _propose_columns(
    layout: type[statement_columns.Layout], file: UploadFile, owner: str, db: Session
) -> dict[str, Any]:
    rows = await _upload_rows(file)
    saved = importer.current_mapping(db, layout.key(owner))
    described = layout.describe(rows, layout.propose(rows))
    return {**described, "owner": owner, "saved": saved[1], "saved_version": saved[0]}


async def _save_columns(
    layout: type[statement_columns.Layout],
    file: UploadFile,
    owner: str,
    columns: str,
    reason: str,
    db: Session,
    user_id: int,
) -> dict[str, Any]:
    rows = await _upload_rows(file)
    try:
        chosen = json.loads(columns)
        if not isinstance(chosen, dict):
            raise ValueError
    except ValueError:
        raise HTTPException(422, "send the columns as a JSON object of field -> heading") from None
    try:
        version = layout.save(
            db,
            user(user_id),
            owner,
            rows,
            {str(k): str(v) for k, v in chosen.items() if v not in (None, "")},
            reason.strip() or None,
        )
    except InvoiceError as exc:
        db.rollback()
        raise HTTPException(422, str(exc)) from None
    return {"owner": owner, "version": version, "columns": chosen}


@router.post("/reconciliation/bank-statement/columns", dependencies=[ratelimit.limited("upload")])
async def propose_bank_columns(
    file: UploadFile,
    db: Db,
    ctx: Annotated[routing.TenantContext, Depends(require("payment.propose"))],
    account: str | None = None,
) -> dict[str, Any]:
    """The columns found in a bank's own statement file for a company bank account, to be confirmed once."""
    return await _propose_columns(statement_columns.BankLayout, file, account or bank_statement.default_account(db), db)


@router.put("/reconciliation/bank-statement/columns", dependencies=[ratelimit.limited("upload")])
async def save_bank_columns(
    file: UploadFile,
    columns: Annotated[str, Form()],
    db: Db,
    ctx: Annotated[routing.TenantContext, Depends(require("payment.propose"))],
    account: str | None = None,
    reason: Annotated[str, Form()] = "",
) -> dict[str, Any]:
    """A person confirms which column is which for a bank account; later files of that account load by themselves."""
    owner = account or bank_statement.default_account(db)
    return await _save_columns(statement_columns.BankLayout, file, owner, columns, reason, db, ctx.user_id)


@router.post("/reconciliation/vendor-statements/columns", dependencies=[ratelimit.limited("upload")])
async def propose_vendor_columns(
    file: UploadFile, supplier: str, db: Db, ctx: Annotated[routing.TenantContext, Depends(require("invoice.book"))]
) -> dict[str, Any]:
    """The columns found in a supplier's own ledger file, to be confirmed once for that supplier."""
    return await _propose_columns(statement_columns.VendorLayout, file, supplier, db)


@router.put("/reconciliation/vendor-statements/columns", dependencies=[ratelimit.limited("upload")])
async def save_vendor_columns(
    file: UploadFile,
    supplier: str,
    columns: Annotated[str, Form()],
    db: Db,
    ctx: Annotated[routing.TenantContext, Depends(require("invoice.book"))],
    reason: Annotated[str, Form()] = "",
) -> dict[str, Any]:
    """AP confirms which column is which in this supplier's ledger; its later statements are read with it."""
    if db.execute(text("select 1 from supplier where code = :s"), {"s": supplier}).first() is None:
        raise HTTPException(404, f"supplier {supplier} does not exist")
    return await _save_columns(statement_columns.VendorLayout, file, supplier, columns, reason, db, ctx.user_id)


@router.get("/reconciliation/bank-lines")
def bank_lines(db: Db, ctx: Ctx) -> list[dict[str, Any]]:
    """Bank statement lines no payment fitted, each with the payments it could be."""
    need_any(db, ctx.user_id, "payment.view", "payment.propose")
    return wire(bank_statement.open_lines(db))  # type: ignore[no-any-return]


@router.get("/reconciliation/bank-lines/matched")
def matched_bank_lines(db: Db, ctx: Ctx) -> list[dict[str, Any]]:
    """Bank statement lines a payment stands for, newest first."""
    need_any(db, ctx.user_id, "payment.view", "payment.propose")
    return wire(bank_statement.matched_lines(db))  # type: ignore[no-any-return]


@router.get("/reconciliation/status")
def status(db: Db, ctx: Ctx) -> dict[str, Any]:
    """How many of the four checks are done for the last month that has ended."""
    need_any(db, ctx.user_id, *BOOKS)
    return recon_status.status(db, business_today())


@router.post("/reconciliation/bank-lines/{line_id}/confirm")
def confirm_bank_line(
    line_id: int,
    payload: dict[str, Any],
    db: Db,
    ctx: Annotated[routing.TenantContext, Depends(require("payment.propose"))],
) -> dict[str, Any]:
    """A person matches an open bank line to a payment (another amount needs a `reason`); a complete run is then marked paid."""
    payment_no = payload.get("payment")
    if not isinstance(payment_no, str) or not payment_no.strip():
        raise HTTPException(422, "name the payment in 'payment'")
    reason = payload.get("reason")
    try:
        return bank_statement.confirm(
            db, line_id, payment_no.strip(), ctx.user_id, today=business_today(), tenant=ctx.slug,
            reason=reason if isinstance(reason, str) else None,
        )  # fmt: skip
    except InvoiceError as exc:
        message = str(exc)
        status = 404 if "does not exist" in message else 403 if message.startswith("segregation") else 409
        raise HTTPException(status, message) from None


@router.post("/reconciliation/bank-lines/{line_id}/not-ours")
def not_ours_bank_line(
    line_id: int,
    payload: dict[str, Any],
    db: Db,
    ctx: Annotated[routing.TenantContext, Depends(require("payment.propose"))],
) -> dict[str, Any]:
    """A person says an open bank line is no payment of ours (bank charges), with a reason (R3.3)."""
    reason = payload.get("reason")
    if not isinstance(reason, str) or not reason.strip():
        raise HTTPException(422, "a reason is needed to mark a bank line as not ours")
    try:
        return wire(bank_statement.not_ours(db, line_id, reason, ctx.user_id, tenant=ctx.slug))  # type: ignore[no-any-return]
    except InvoiceError as exc:
        message = str(exc)
        raise HTTPException(404 if "does not exist" in message else 409, message) from None


@router.post("/reconciliation/bank-lines/{line_id}/bank-charge")
def bank_charge_line(
    line_id: int,
    payload: dict[str, Any],
    db: Db,
    ctx: Annotated[routing.TenantContext, Depends(require("payment.propose"))],
) -> dict[str, Any]:
    """A person records an open withdrawal as a bank charge, booked to the bank charges account (owner 11 Dec)."""
    reason = payload.get("reason")
    said = reason if isinstance(reason, str) else None
    try:
        return wire(bank_statement.bank_charge(db, line_id, said, ctx.user_id, tenant=ctx.slug))  # type: ignore[no-any-return]
    except InvoiceError as exc:
        message = str(exc)
        raise HTTPException(404 if "does not exist" in message else 409, message) from None


@router.post("/reconciliation/vendor-statements/{statement_id}/lines/{line_id}/resolve")
def resolve_statement_line(
    statement_id: int,
    line_id: int,
    payload: dict[str, Any],
    db: Db,
    ctx: Annotated[routing.TenantContext, Depends(require("invoice.book"))],
) -> dict[str, Any]:
    """AP marks a difference on a supplier's statement explained, with a note (R3.2)."""
    row_id = db.execute(
        text("select id from vendor_statement_line where statement_id = :s and row_no = :r"),
        {"s": statement_id, "r": line_id},
    ).scalar()
    if row_id is None:
        raise HTTPException(404, f"line {line_id} is not on statement {statement_id}")
    try:
        return wire(vendor_statement.resolve(db, statement_id, int(row_id), payload.get("note"), ctx.user_id))  # type: ignore[no-any-return]
    except InvoiceError as exc:
        message = str(exc)
        raise HTTPException(
            404 if "not on statement" in message else 409 if "already" in message or "matched" in message else 422,
            message,
        ) from None


@router.get("/reconciliation/msme/year-end")
def msme_year_end(db: Db, ctx: Ctx, fy: str | None = None) -> dict[str, Any]:
    """Small suppliers at 31 March: principal unpaid, past the deadline, and the interest due and paid (R3.4)."""
    need_any(db, ctx.user_id, *BOOKS)
    from p2p.invoices import period_close  # noqa: PLC0415 - the year-end figures are block 13's

    year = fy or financial_year(business_today())
    try:
        return wire(period_close.msme_year_end(db, year))  # type: ignore[no-any-return]
    except period_close.PeriodCloseError as exc:
        raise HTTPException(exc.status, str(exc)) from None


@router.get("/reconciliation/msme/year-end-banner")
def msme_banner(db: Db, ctx: Ctx) -> dict[str, Any]:
    """From 1 March: how many small-supplier invoices will be past their deadline at 31 March (R3.4)."""
    need_any(db, ctx.user_id, *BOOKS)
    from p2p.invoices import period_close  # noqa: PLC0415

    return wire(period_close.banner(db))  # type: ignore[no-any-return]
