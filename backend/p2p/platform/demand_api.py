"""Demand from the ERP: our templates to download, a file to upload (checked, or loaded, with the changes it applied),
the column mapping per kind of file, the imports and changes so far, and closing a case a change left for a person."""

import csv
import tempfile
from pathlib import Path
from typing import Annotated, Any
from zipfile import BadZipFile

from fastapi import APIRouter, Depends, HTTPException, UploadFile
from fastapi.responses import Response
from sqlalchemy import text
from sqlalchemy.orm import Session

from p2p.platform import files, ratelimit, routing
from p2p.platform.permissions import need_any, require
from p2p.platform.sod import user
from p2p.requests import demand, demand_cases, demand_results
from p2p.requests.demand_files import KINDS, TEMPLATES

router = APIRouter(prefix="/api/demand", tags=["demand"])
Db = Annotated[Session, Depends(routing.tenant_session)]
Importer = Annotated[routing.TenantContext, Depends(require("demand.import"))]
Ctx = Annotated[routing.TenantContext, Depends(routing.tenant_context)]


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
                "required": list(f.required),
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


@router.post("/import/{kind}", dependencies=[ratelimit.limited("upload")])
async def import_file(kind: str, file: UploadFile, db: Db, ctx: Importer, dry_run: bool = False) -> dict[str, Any]:
    """Check (dry_run) or load one ERP file, CSV or Excel. Every row left out comes back with its line and reason."""
    _demand_kind(kind)
    name = (file.filename or "").lower()
    suffix = ".xlsx" if name.endswith(".xlsx") else ".csv" if name.endswith(".csv") else None
    if suffix is None:
        raise HTTPException(422, "an ERP file must be a .csv or .xlsx file")
    data = await file.read(files.MAX_BYTES + 1)
    if len(data) > files.MAX_BYTES:
        raise HTTPException(413, "File is too large")
    uploaded = (file.filename or "").replace("\\", "/").rsplit("/", 1)[-1].strip()[:200] or f"{kind}{suffix}"
    with tempfile.TemporaryDirectory() as folder:
        path = Path(folder) / f"{kind}{suffix}"
        path.write_bytes(data)
        try:
            if kind != "erp_pr" and suffix == ".csv":
                with path.open(encoding="utf-8-sig", newline="") as handle:
                    columns = set(next(csv.reader(handle), []))
                if {"pr_no", "line_no", "item_code"} <= columns:
                    raise HTTPException(422, "Choose ERP purchase requisitions as the file kind and check this file again.")
            report = demand.import_demand(
                db, path, actor=user(ctx.user_id), dry_run=dry_run, kind=kind, tenant=ctx.slug, source_name=uploaded
            )
        except (BadZipFile, UnicodeError, csv.Error) as exc:
            raise HTTPException(422, "The file could not be read. Export it as UTF-8 CSV or a valid Excel workbook.") from exc
    if dry_run and not (report.rows_loaded or report.rows_changed or report.already_loaded):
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
        "material_requests": report.material_requests,
        "changes": [c.view() for c in report.changes],
        "warnings": [p.reason for p in report.warnings],
        "rejected": [{"line": p.line, "reason": p.reason} for p in report.rejected],
        "documents": demand_results.documents(db, report.import_id, ctx.user_id)
        if report.import_id is not None
        else None,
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
