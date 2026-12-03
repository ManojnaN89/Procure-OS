"""The company's state, its readiness, going live, and the cutover import (block 0d) for the admin app.

Going live is a control change applied at once (D60): one administrator with `admin.settings` makes it when readiness
passes; the setup history, the audit log and the director's email record it. Loading the open documents of the old system is for the people with `company.cutover`, only in cutover.
"""

import tempfile
from pathlib import Path
from typing import Annotated, Any

from fastapi import APIRouter, Depends, File, Form, HTTPException, Response, UploadFile
from fastapi.responses import JSONResponse
from pydantic import BaseModel
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from p2p.config import get_settings
from p2p.formulas.calendar import business_today
from p2p.platform import (
    audit,
    company_state,
    cutover_import,
    outbox,
    ratelimit,
    readiness,
    routing,
    setting_changes,
    tenants,
    users,
)
from p2p.platform.control_models import Tenant
from p2p.platform.files import MAX_BYTES
from p2p.platform.permissions import can_anywhere, need_any, require
from p2p.platform.rows import rows as _rows
from p2p.platform.setting_changes import Change
from p2p.platform.sod import Actor
from p2p.platform.sod import user as user_actor

router = APIRouter(prefix="/api/company", tags=["company"])
Db = Annotated[Session, Depends(routing.tenant_session)]
Ctx = Annotated[routing.TenantContext, Depends(routing.tenant_context)]
Loader = Annotated[routing.TenantContext, Depends(require("company.cutover"))]
SettingsAdmin = Annotated[routing.TenantContext, Depends(require("admin.settings"))]
READERS = ("admin.users", "admin.rules", "admin.settings", "audit.view")


class GoLive(BaseModel):
    reason: str = ""


@router.get("/state")
def state(db: Db, ctx: Ctx) -> dict[str, Any]:
    """The company's state and since when; its history for administrators and auditors."""
    with tenants.control_session() as s:
        row = s.scalars(select(Tenant).where(Tenant.slug == ctx.slug)).one()
        found = {
            "slug": row.slug, "name": row.name, "state": row.state, "since": row.state_changed_at.isoformat(),
            "before_suspension": row.state_before_suspension, "banner": company_state.banner(row.state),
        }  # fmt: skip
    history = company_state.history(ctx.slug) if any(can_anywhere(db, ctx.user_id, a) for a in READERS) else []
    people = (
        {f"user:{r['user_id']}": r["display_name"] for r in _rows(db, "select user_id, display_name from user_profile")}
        if history
        else {}
    )
    return {**found, "history": [{**row, "by_name": people.get(str(row["by"]))} for row in history]}


@router.get("/readiness")
def get_readiness(db: Db, ctx: Ctx, group: str = "all") -> dict[str, Any]:
    need_any(db, ctx.user_id, *READERS)
    if group not in readiness.GROUPS:
        raise HTTPException(422, f"group must be one of {', '.join(readiness.GROUPS)}")
    result = readiness.check(db, ctx.slug, group=group).view()
    for check in result["checks"]:
        check["findings"] = readiness_findings(check)
    return result


_FIXES = {
    "admins": ("Company administrator", "people", "People and roles"),
    "approval_bands": ("Company administrator", "rules", "Approval rules"),
    "approvers": ("Company administrator", "rules", "Approval rules"),
    "separation": ("Company administrator", "people", "People and roles"),
    "duties": ("Company administrator", "people", "People and roles"),
    "pending_changes": ("Approver for the pending change", "go-live", "Go live"),
    "company_bank": ("Company administrator", "company", "Company profile"),
    "supplier_bank": ("Supplier bank verifier", "supplier-checks", "Supplier checks"),
    "holidays": ("Company administrator", "places", "Places"),
    "stock_position": ("Company administrator", "stock", "Load opening stock"),
    "cutover_import": ("Platform team and cutover loader", "go-live", "Open cutover loads"),
    "close_ready": ("Finance", "contracts", "Contracts and prices"),
    "non_po_rules": ("Company administrator", "rules", "Approval rules"),
    "payment_payers": ("Company administrator", "rules", "Approval rules"),
}


def readiness_findings(check: dict[str, Any]) -> list[dict[str, str]]:
    """Words, owners and destinations for the checks that actually ran."""
    code = check["code"]
    findings = []
    for problem in check["problems"]:
        owner, step, label = _FIXES.get(code, ("Company administrator", "company", "Company profile"))
        message = problem[0].upper() + problem[1:]
        href = ""
        if code == "masters":
            if check["title"] == "Draft contracts":
                owner, step, label, href = (
                    "Contract activator",
                    "contracts",
                    "Review draft contracts",
                    "#/contracts?tab=draft",
                )
            elif problem == "no active supplier":
                owner, step, label = "Supplier activation role", "supplier-checks", "Supplier checks"
                message = "0 active suppliers. Complete identity and document checks, then activate a supplier."
            elif problem == "no items":
                step, label, message = "items", "Load items", "0 items loaded. Load at least one item."
            elif problem == "no location holds stock":
                step, label, message = "places", "Add stock locations", "0 locations hold stock. Add one."
        elif code == "pending_changes":
            href, label = "#/configuration/go-live?area=pending_changes", "Review pending changes"
        elif problem == "no opening stock and no stock history loaded":
            message = "0 opening stock records and no stock history loaded. Load opening stock or import stock history."
        elif problem == "no standard price versions: PPV cannot be measured":
            message = "Standard prices not loaded — price variance (PPV) cannot be measured until they are"
            href, label = "#/budgets-period-close/prices", "Standard prices"
        elif code == "company_bank":
            message = "0 company bank accounts. Add a bank account for payments."
        elif code == "supplier_bank":
            href, label = "#/supplier-checks?tab=bank", "Review bank accounts"
        elif code == "duties":
            message = "Assign five different people to request, approve, receive stock, approve invoices and pay."
        elif problem == "the open documents have not been loaded yet":
            message = "Load the open orders, receipts and invoices from your previous system during cutover."
        elif code == "approvers":
            message = message.replace("_", " ")
        finding = {"message": message, "owner": owner, "step": step, "label": label}
        if href:
            finding["href"] = href
        findings.append(finding)
    return findings


def _not_ready(result: readiness.Readiness) -> JSONResponse:
    findings = [
        item
        for check in result.checks
        if not check.ok and check.severity == "blocker"
        for item in readiness_findings(check.view())
    ]
    return JSONResponse(
        {
            "detail": "Resolve the readiness blockers before going live.",
            "blockers": result.blockers,
            "findings": findings,
        },
        status_code=422,
    )


@router.post("/go-live", response_model=None)
def go_live(body: GoLive, db: Db, ctx: SettingsAdmin) -> dict[str, Any] | JSONResponse:
    """Go live at once when the company is ready: 200 with the applied change, or 422 with the blockers."""
    if not body.reason.strip():
        raise HTTPException(422, "a reason is needed")
    current = company_state.state_of(ctx.slug)
    if current != "cutover":
        raise HTTPException(409, f"the company is {current}; only a company in cutover goes live")
    result = readiness.check(db, ctx.slug)
    if not result.ready:
        return _not_ready(result)
    return setting_changes.submit(
        db, user_actor(ctx.user_id), "company_go_live", {}, body.reason.strip(), tenant=ctx.slug
    )


def cutover_blockers(db: Session, slug: str) -> dict[str, Any] | None:
    result = readiness.check(db, slug, group="setup")
    if result.ready:
        return None
    return {
        "detail": "Resolve the setup readiness blockers before cutover.",
        "blockers": result.blockers,
        "findings": [
            finding
            for check in result.checks
            if not check.ok and check.severity == "blocker"
            for finding in readiness_findings(check.view())
        ],
    }


def _latest_cutover_request(db: Session, slug: str) -> dict[str, str] | None:
    matches = _rows(
        db,
        "select after->>'requested_on' as requested_on, after->>'requested_by' as requested_by "
        "from audit_event where action = 'company.request_cutover' and entity = 'company' and entity_id = :slug "
        "order by id desc limit 1",
        slug=slug,
    )
    return matches[0] if matches else None


@router.get("/request-cutover")
def cutover_request_status(db: Db, ctx: SettingsAdmin) -> dict[str, Any]:
    return {"request": _latest_cutover_request(db, ctx.slug)}


def _request_cutover(db: Session, ctx: routing.TenantContext) -> dict[str, Any] | JSONResponse:
    slug = ctx.slug
    # The company database lock lets repeated clicks share one audit row and one email.
    db.execute(select(func.pg_advisory_xact_lock(func.hashtext("company.request_cutover"))))
    company_state.check_move(company_state.state_of(slug), "cutover")
    if existing := _latest_cutover_request(db, slug):
        return {"request": existing}
    if blocked := cutover_blockers(db, slug):
        return JSONResponse(blocked, status_code=422)
    try:
        recipient = users.normalise_email(get_settings().superadmin_email)
    except ValueError:
        raise HTTPException(503, "The platform team’s email address is unavailable.") from None
    name = _rows(db, "select display_name from user_profile where user_id = :uid", uid=ctx.user_id)[0]["display_name"]
    details = {"requested_on": business_today().isoformat(), "requested_by": name}
    message_id = outbox.queue_email(
        db,
        to=recipient,
        subject="Company cutover requested",
        body=f"{name} requested cutover for {slug} on {details['requested_on']}. Open Clients to review the request.",
        linked_type="cutover_request",
        linked_ref=slug,
    )
    audit.record(
        db, user_actor(ctx.user_id), "company.request_cutover", "company", slug,
        after={**details, "message_id": message_id},
    )  # fmt: skip
    db.commit()
    return {"request": details}


@router.post("/request-cutover", response_model=None)
def request_cutover(db: Db, ctx: SettingsAdmin) -> dict[str, Any] | JSONResponse:
    return _request_cutover(db, ctx)


@setting_changes.handler("company_go_live", "admin.settings")
def _go_live(db: Session, actor: Actor, args: dict[str, Any], reason: str, apply: bool) -> Change:
    slug = company_state.slug_of_session(db)
    current = company_state.state_of(slug)
    if current != "cutover":
        raise HTTPException(409, f"the company is {current}; only a company in cutover goes live")
    result = readiness.check(db, slug)
    if not result.ready:
        titles = [check.title for check in result.checks if not check.ok and check.severity == "blocker"]
        raise HTTPException(422, f"Clear the go-live blockers first. Review {', '.join(titles)}.")
    change = Change(area="company", key="state", old="cutover", new="live", result={"state": "live"})
    if not apply:
        return change
    from p2p.platform.setup_api import record_history  # noqa: PLC0415 - the setup screens build on this module

    audit.record(db, actor, "company.readiness", "company", slug, after=result.view(), reason=reason)
    # the history row and the director's email first, in this transaction: the state move commits in the control
    # database, and this transaction commits right after it (a refused move leaves neither)
    record_history(db, actor, "company", "state", "cutover", "live", reason)
    company_state.move(slug, "live", actor=actor, reason=reason, db=db)
    db.commit()
    return change


# ---- the cutover import ---------------------------------------------------------------------------------------------


@router.post("/cutover/import", dependencies=[ratelimit.limited("upload")])
async def cutover_files(
    db: Db,
    ctx: Loader,
    files: Annotated[list[UploadFile], File()],
    dry_run: Annotated[bool, Form()] = True,
    reason: Annotated[str | None, Form()] = None,
) -> dict[str, Any]:
    """Check (dry run, the default) or load the open documents: the files of the cutover templates, CSV or Excel."""
    if not dry_run and reason is not None and not reason.strip():
        raise HTTPException(422, "a reason is needed")
    with tempfile.TemporaryDirectory() as folder:
        for upload in files:
            name = Path(upload.filename or "").name.lower()
            stem, suffix = Path(name).stem, Path(name).suffix
            if stem not in cutover_import.FILES or suffix not in (".csv", ".xlsx"):
                raise HTTPException(422, f"{name or 'a file'} is not a cutover file: {', '.join(cutover_import.FILES)}")
            data = await upload.read(MAX_BYTES + 1)
            if len(data) > MAX_BYTES:
                raise HTTPException(413, "File is too large")
            (Path(folder) / f"{stem}{suffix}").write_bytes(data)
        report = cutover_import.import_cutover(db, Path(folder), user_id=ctx.user_id, dry_run=dry_run, reason=reason)
    return report.view()


@router.get("/cutover/imports")
def imports(db: Db, ctx: Loader) -> list[dict[str, Any]]:
    return [
        {**r, "at": r["at"].isoformat()}
        for r in _rows(
            db,
            "select i.*, p.display_name as imported_by_name, a.reason from cutover_import i "
            "left join user_profile p on p.user_id = i.imported_by "
            "left join lateral (select reason from audit_event where entity = 'cutover_import' "
            "and action = 'cutover.import' and entity_id = i.id::text order by id desc limit 1) a on true "
            "order by i.id desc limit 50",
        )
    ]


@router.get("/cutover/templates/{kind}")
def template(kind: str, ctx: Loader) -> Response:
    columns = cutover_import.FILES.get(kind)
    if columns is None:
        raise HTTPException(404, f"no cutover template {kind}")
    return Response(
        ",".join(columns) + "\n",
        media_type="text/csv",
        headers={"Content-Disposition": f'attachment; filename="{kind}.csv"'},
    )
