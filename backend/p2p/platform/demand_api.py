"""Demand from the ERP: our templates to download, a file to upload (checked, or loaded, with the changes it applied),
the column mapping per kind of file, the imports and changes so far, and closing a case a change left for a person."""

import csv
import json
import tempfile
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path
from typing import Annotated, Any
from zipfile import BadZipFile

from fastapi import APIRouter, Depends, Form, HTTPException, UploadFile
from fastapi.responses import Response
from sqlalchemy import text
from sqlalchemy.orm import Session

from p2p.formulas.calendar import business_today
from p2p.masters.importer import MappingError
from p2p.platform import company_state, files, ratelimit, routing
from p2p.platform.permissions import SCREENS, can, need_any, reads, require
from p2p.platform.sod import user
from p2p.receiving import erp_receipts
from p2p.requests import demand, demand_cases, demand_results, material
from p2p.requests.demand_files import ERP_RECEIPT, KINDS, TEMPLATES

router = APIRouter(prefix="/api/demand", tags=["demand"])
Db = Annotated[Session, Depends(routing.tenant_session)]
Importer = Annotated[routing.TenantContext, Depends(require("demand.import"))]
Ctx = Annotated[routing.TenantContext, Depends(routing.tenant_context)]
Receiver = Annotated[routing.TenantContext, Depends(require("grn.create"))]


def _kind(kind: str) -> str:
    if kind not in TEMPLATES:
        raise HTTPException(404, f"There is no kind of file called {kind}. Choose one of: {', '.join(TEMPLATES)}.")
    return kind


def _demand_kind(kind: str) -> str:
    """What the demand import reads. The goods receipts template is served here too, but its file is loaded through
    `POST /api/receiving/import` (block 9), never as demand."""
    if kind not in KINDS:
        raise HTTPException(
            404,
            f"There is no kind of demand file called {kind}. Choose one of: {', '.join(KINDS)}. "
            "A goods receipt file goes to the receipt import.",
        )
    return kind


@router.get("/kinds")
def kinds(db: Db, ctx: Importer) -> list[dict[str, Any]]:
    """Each kind of ERP file with our columns and the client's names for them (the mapping in use)."""
    out = []
    for f in TEMPLATES.values():
        version, mapping = demand.current_mapping(db, f.kind)
        out.append(
            {
                "kind": f.kind,
                "title": f.title,
                "columns": [c for c, _ in f.columns],
                "required": list(ERP_RECEIPT.receipt_columns if f is ERP_RECEIPT else f.required),
                "mapping_version": version,
                "mapping": mapping,
            }
        )
    return out


@router.get("/templates/{kind}")
def template(kind: str, ctx: Importer) -> Response:
    body = "﻿" + demand.template_csv(_kind(kind))
    return Response(
        content=body.encode("utf-8"),
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="{kind}.csv"'},
    )


@router.put("/mappings/{kind}")
def save_mapping(kind: str, payload: dict[str, Any], db: Db, ctx: Importer) -> dict[str, Any]:
    """A new version of the mapping: {"columns": {our column: the client's column}}."""
    columns = payload.get("columns")
    if not isinstance(columns, dict):
        raise HTTPException(422, "columns must map our column names to the client's")
    try:
        version = demand.save_mapping(db, user(ctx.user_id), _kind(kind), {str(k): str(v) for k, v in columns.items()})
    except demand.DemandError as exc:
        raise HTTPException(422, str(exc)) from None
    return {"kind": kind, "version": version}


def confirmed_columns(value: str | None, *, dry_run: bool) -> dict[str, str] | None:
    if value is None:
        return None
    if dry_run:
        raise HTTPException(422, "Confirm and load to save your column selections.")
    try:
        columns = json.loads(value)
    except ValueError:
        raise HTTPException(422, "Column selections must be a JSON object.") from None
    if not isinstance(columns, dict) or not all(isinstance(v, str) and v for v in columns.values()):
        raise HTTPException(422, "Each column selection must name a column in the file.")
    return columns


@asynccontextmanager
async def uploaded_table(file: UploadFile) -> AsyncIterator[tuple[Path, str]]:
    """Read one bounded CSV or Excel upload and remove it after its caller finishes."""
    name = (file.filename or "").lower()
    suffix = ".xlsx" if name.endswith(".xlsx") else ".csv" if name.endswith(".csv") else None
    if suffix is None:
        raise HTTPException(422, "an ERP file must be a .csv or .xlsx file")
    data = await file.read(files.MAX_BYTES + 1)
    if len(data) > files.MAX_BYTES:
        raise HTTPException(413, "File is too large")
    uploaded = (file.filename or "").replace("\\", "/").rsplit("/", 1)[-1].strip()[:200] or f"upload{suffix}"
    if not data:
        raise HTTPException(422, f"{uploaded} is empty.")
    with tempfile.TemporaryDirectory() as folder:
        path = Path(folder) / f"upload{suffix}"
        path.write_bytes(data)
        try:
            yield path, uploaded
        except MappingError as exc:
            raise HTTPException(422, str(exc)) from None
        except (BadZipFile, UnicodeError, csv.Error) as exc:
            raise HTTPException(
                422, f"{uploaded} could not be read. Export it as UTF-8 CSV or a valid Excel workbook."
            ) from exc


@router.post("/import/{kind}", dependencies=[ratelimit.limited("upload")])
async def import_file(
    kind: str,
    file: UploadFile,
    db: Db,
    ctx: Importer,
    dry_run: bool = False,
    columns: Annotated[str | None, Form()] = None,
) -> dict[str, Any]:
    """Check or load one ERP file, or return a mapping proposal for confirmation."""
    _demand_kind(kind)
    if not dry_run and company_state.state_of(ctx.slug) == "setup":
        raise HTTPException(409, "You can check demand files during setup. Load them during cutover or after go-live.")
    confirmed = confirmed_columns(columns, dry_run=False)
    async with uploaded_table(file) as (path, uploaded):
        if kind != "erp_pr" and path.suffix == ".csv":
            with path.open(encoding="utf-8-sig", newline="") as handle:
                reader = csv.reader(handle)
                headers = set(next(reader, []))
                if {"pr_no", "line_no", "item_code"} <= headers and any(
                    any(cell.strip() for cell in row) for row in reader
                ):
                    raise HTTPException(
                        422, f"{uploaded} looks like an ERP purchase requisitions file. Choose that file kind."
                    )
        report = demand.import_demand(
            db,
            path,
            actor=user(ctx.user_id),
            dry_run=dry_run,
            kind=kind,
            tenant=ctx.slug,
            source_name=uploaded,
            confirmed=confirmed,
        )
    matching = report.column_matches.get(kind)
    if matching and matching.status == "invalid_file":
        raise HTTPException(422, matching.reason)
    if matching is None and dry_run and not (report.rows_loaded or report.rows_changed or report.already_loaded):
        if problem := next((p for p in report.rejected if p.line <= 1), None):
            raise HTTPException(422, f"The file does not match {KINDS[kind].title}. {problem.reason}")
    return {
        "summary": demand.summary(report),
        "dry_run": report.dry_run,
        "import_id": report.import_id,
        "file_name": uploaded,
        "loaded": report.rows_loaded,
        "changed": report.rows_changed,
        "already_loaded": report.already_loaded,
        "skipped_rows": report.skipped_rows,
        "mapping_version": report.mappings.get(kind, 0),
        "mrp_queued": report.mrp_queued,
        "column_matching": matching.view() if matching else None,
        "material_requests": report.material_requests,
        "changes": [c.view() for c in report.changes],
        "routed": [r.view() for r in report.routed],
        "warnings": [p.reason for p in report.warnings],
        "rejected": [{"line": p.line, "reason": p.reason} for p in report.rejected],
        "documents": demand_results.documents(db, report.import_id, ctx.user_id)
        if report.import_id is not None
        else None,
    }


@router.post("/receipts", dependencies=[ratelimit.limited("upload")])
async def upload_receipts(
    file: UploadFile,
    db: Db,
    ctx: Receiver,
    dry_run: bool = False,
    columns: Annotated[str | None, Form()] = None,
) -> dict[str, Any]:
    """The file screen's receipt upload, with the same mapping confirmation as demand."""
    confirmed = confirmed_columns(columns, dry_run=dry_run)
    async with uploaded_table(file) as (path, uploaded):
        report = erp_receipts.import_receipts(
            db,
            ctx.slug,
            path,
            actor=user(ctx.user_id),
            user_id=ctx.user_id,
            dry_run=dry_run,
            confirmed=confirmed,
            source_name=uploaded,
        )
    return {
        "dry_run": dry_run,
        "file_name": uploaded,
        "loaded": report.rows_loaded,
        "changed": len(report.changed_rows),
        "already_loaded": report.already,
        "reversed": report.reversed,
        "mapping_version": report.mapping_version,
        "column_matching": report.column_matching.view() if report.column_matching else None,
        "rejected": [{"line": p.line, "reason": p.reason} for p in report.rejected],
        "warnings": report.changed_rows,
    }


@router.get("/changes")
def changes(db: Db, ctx: Ctx, import_id: int | None = None, doc_no: str | None = None) -> dict[str, Any]:
    """The changes the ERP's files made, newest first: what changed and what it did (requests cut, stock released, cases)."""
    need_any(db, ctx.user_id, "demand.import", "stock.view")
    return {"changes": demand.list_changes(db, import_id=import_id, doc_no=doc_no)}


@router.post("/cases/{task_id}/close")
def close_case(task_id: int, payload: dict[str, Any], db: Db, ctx: Ctx) -> dict[str, Any]:
    """The owner of a case a change left (or someone who acts for them) says what was done: {"outcome", "note"}."""
    try:
        return demand_cases.close(
            db,
            ctx.slug,
            ctx.user_id,
            task_id,
            str(payload.get("outcome") or ""),
            payload.get("note") and str(payload["note"]),
        )
    except demand_cases.CaseError as exc:
        raise HTTPException(exc.status, str(exc)) from None


@router.get("/imports")
def imports(db: Db, ctx: Importer, before_id: int | None = None, import_id: int | None = None) -> list[dict[str, Any]]:
    """Every import so far, newest first: where it came from, the file, when, what it loaded, and the orders it made."""
    rows = db.execute(
        text(
            "select id, source, files, loaded, changed, already_loaded, rejected, imported_by, imported_at "
            "from demand_import where (cast(:before as bigint) is null or id < :before) "
            "and (cast(:id as bigint) is null or id = :id) order by id desc limit 50"
        ),
        {"before": before_id, "id": import_id},
    ).mappings()
    out = [{**r, "imported_at": r["imported_at"].isoformat(), "orders": []} for r in rows]
    if out:
        orders = db.execute(
            text(
                "select o.import_id, o.order_no, o.product_code, o.qty, o.need_by, o.status, "
                "(select count(*) from material_requirement m where m.production_order_id = o.id) as lines "
                "from production_order o where o.import_id = any(:ids) order by o.order_no"
            ),
            {"ids": [r["id"] for r in out]},
        ).mappings()
        by_import: dict[int, list[dict[str, Any]]] = {}
        for o in orders:
            by_import.setdefault(o["import_id"], []).append(
                {
                    "order_no": o["order_no"],
                    "product_code": o["product_code"],
                    "qty": str(o["qty"]),
                    "need_by": o["need_by"].isoformat(),
                    "status": o["status"],
                    "lines": o["lines"],
                }
            )
        for r in out:
            r["orders"] = by_import.get(r["id"], [])
    return out


@router.get("/imports/{import_id}")
def import_result(import_id: int, db: Db, ctx: Importer) -> dict[str, Any]:
    exists = db.execute(text("select id from demand_import where id = :id"), {"id": import_id}).scalar()
    if exists is None:
        raise HTTPException(404, "That import could not be found.")
    return demand_results.documents(db, import_id, ctx.user_id)


@router.get("/plan-readiness", dependencies=[reads("plan")])
def plan_readiness(db: Db, ctx: Ctx) -> dict[str, Any]:
    """Readiness counts current component lines covered by issued or reserved stock, by plan and location."""
    summary: dict[tuple[str, str, str], dict[str, Any]] = {}
    for request in material.listing(db):
        kind, location = request["source_kind"], request["location_code"]
        if kind not in {"production_order", "joiner"} or request["status"] == "cancelled":
            continue
        if not any(can(db, ctx.user_id, action, location=location) for action in SCREENS["plan"]):
            continue
        key = kind, location, request["order_no"]
        row = summary.setdefault(
            key,
            {
                "kind": kind,
                "plan_no": request["order_no"],
                "location_code": location,
                "material_request": request["no"],
                "department": request["department_name"],
                "need_by": request["need_by"].isoformat(),
                "items": 0,
                "ready": 0,
                "short": 0,
                "on_order": 0,
            },
        )
        row["need_by"] = min(row["need_by"], request["need_by"].isoformat())
        for line in request["lines"]:
            if line["status"] == "cancelled" or not line["need_qty"]:
                continue
            row["items"] += 1
            in_hand = line["reserved_qty"] + line["issued_qty"]
            ordered = sum(
                (part["qty"] for part in line["supply"] if part["doc_type"] == "po" and part["timely"]), Decimal(0)
            )
            if in_hand >= line["need_qty"]:
                row["ready"] += 1
            elif in_hand + ordered >= line["need_qty"]:
                row["on_order"] += 1
            else:
                row["short"] += 1
    for row in summary.values():
        row["readiness_pct"] = (
            int((Decimal(100) * row["ready"] / row["items"]).quantize(Decimal(1), rounding=ROUND_HALF_UP))
            if row["items"]
            else None
        )
    return {"as_of": business_today().isoformat(), "rows": list(summary.values())}
