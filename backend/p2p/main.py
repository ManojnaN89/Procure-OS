import importlib
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any

from fastapi import FastAPI, Request, Response
from fastapi.responses import JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from sqlalchemy.exc import SQLAlchemyError

from p2p.config import REPO_ROOT, check_startup, extra_modules, get_settings
from p2p.masters.org import router as org_router
from p2p.platform import db_logins, logs, tenants
from p2p.platform.activity_api import router as activity_router
from p2p.platform.admin_api import router as admin_router
from p2p.platform.agent_api import router as agent_router
from p2p.platform.ai_api import router as ai_router
from p2p.platform.ai_models_api import router as ai_models_router
from p2p.platform.approval_inbox_api import router as approval_inbox_router
from p2p.platform.approval_link_api import router as approval_link_router
from p2p.platform.auth import router as auth_router
from p2p.platform.autopilot_ai_api import router as autopilot_ai_router
from p2p.platform.autopilot_api import router as autopilot_router
from p2p.platform.autopilot_buying_api import router as autopilot_buying_router
from p2p.platform.autopilot_demand_api import router as autopilot_demand_router
from p2p.platform.autopilot_receipt_api import router as autopilot_receipt_router
from p2p.platform.bank_details_link_api import router as bank_details_link_router
from p2p.platform.board_api import router as board_router
from p2p.platform.budget_api import router as budget_router
from p2p.platform.buying_rules_api import router as buying_rules_router
from p2p.platform.clients_api import router as clients_router
from p2p.platform.close_api import router as close_router
from p2p.platform.combine_api import router as combine_router
from p2p.platform.company_api import router as company_router
from p2p.platform.company_state import StateError
from p2p.platform.contract_link_api import router as contract_link_router
from p2p.platform.cost_recipe_api import router as cost_recipe_router
from p2p.platform.demand_api import router as demand_router
from p2p.platform.demand_edit_api import router as demand_edit_router
from p2p.platform.dev_switch import MarkSwitchedRequests
from p2p.platform.dev_switch import router as dev_switch_router
from p2p.platform.email_inbox_api import router as email_inbox_router
from p2p.platform.erp_api import router as erp_router
from p2p.platform.export_api import router as export_router
from p2p.platform.files import router as files_router
from p2p.platform.forward_buy_api import router as forward_buy_router
from p2p.platform.guides_api import router as guides_router
from p2p.platform.invoice_api import router as invoice_router
from p2p.platform.invoice_intake_api import router as invoice_intake_router
from p2p.platform.labels import router as labels_router
from p2p.platform.manager_api import router as manager_router
from p2p.platform.master_api import router as master_router
from p2p.platform.material_api import router as material_router
from p2p.platform.material_api import store_router
from p2p.platform.message_api import router as message_router
from p2p.platform.mrp_api import router as mrp_router
from p2p.platform.mrp_setup_api import router as mrp_setup_router
from p2p.platform.negotiation_api import router as negotiation_router
from p2p.platform.observation_api import router as observation_router
from p2p.platform.order_api import router as order_router
from p2p.platform.payment_api import router as payment_router
from p2p.platform.period_rfq_api import router as period_rfq_router
from p2p.platform.permissions import Refused
from p2p.platform.price_api import router as price_router
from p2p.platform.prospect_api import router as prospect_router
from p2p.platform.quote_api import router as quote_router
from p2p.platform.reconciliation_api import router as reconciliation_router
from p2p.platform.record_history_api import router as record_history_router
from p2p.platform.returns_api import router as returns_router
from p2p.platform.service_entry_api import router as service_entry_router
from p2p.platform.setup_api import router as setup_router
from p2p.platform.sod_review_api import router as sod_review_router
from p2p.platform.stock_api import router as stock_router
from p2p.platform.supplier_agent_api import router as supplier_agent_router
from p2p.platform.supplier_checks_api import router as supplier_checks_router
from p2p.platform.supplier_controls_api import router as supplier_controls_router
from p2p.platform.supplier_link_api import router as supplier_link_router
from p2p.platform.supplier_onboarding_api import router as supplier_onboarding_router
from p2p.platform.supplier_portal_api import router as supplier_portal_router
from p2p.platform.supplier_registration_api import router as supplier_registration_router
from p2p.platform.trace_api import router as trace_router
from p2p.platform.ui_api import router as ui_router
from p2p.platform.ui_api import sockets as ui_sockets
from p2p.platform.workspace_api import router as workspace_router

# The interactive API pages describe every route to anyone who opens them: off unless the setting api_docs is on.
_docs = get_settings().api_docs
app = FastAPI(
    title="P2P platform",
    version="0.0.1",
    docs_url="/docs" if _docs else None,
    redoc_url="/redoc" if _docs else None,
    openapi_url="/openapi.json" if _docs else None,
)
logs.install(app)
check_startup()  # production refuses to start without real secrets; dev only warns
app.add_middleware(MarkSwitchedRequests)  # development only, with dev_switch_router: remove before release
for _module in extra_modules(get_settings()):  # production loads only the platform's own modules
    importlib.import_module(_module)


@app.exception_handler(Refused)
def _permission_refused(_: Request, exc: Refused) -> JSONResponse:
    """A refusal for a missing permission: the sentence in `detail`, and the permission code beside it."""
    return JSONResponse({"detail": exc.detail, "permission": exc.permission}, status_code=403)


@app.exception_handler(StateError)
def _state_refused(_: Request, exc: StateError) -> JSONResponse:
    """What the company's state does not allow (an import in the wrong state, D-02): 409 with the reason."""
    return JSONResponse({"detail": str(exc)}, status_code=exc.status)


SECURITY_HEADERS = {
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",  # the signed links carry their token in the address
    "X-Frame-Options": "DENY",
    "Permissions-Policy": "camera=(), microphone=(), geolocation=()",  # the voice buttons have no backend (no /api/voice)
}


@app.middleware("http")
async def security_headers(request: Request, call_next: Callable[[Request], Awaitable[Response]]) -> Response:
    """Headers every response carries; what the API sends is business data, so no browser or proxy keeps a copy."""
    response = await call_next(request)
    for name, value in SECURITY_HEADERS.items():
        response.headers.setdefault(name, value)
    path = request.url.path
    if path.startswith("/api/files/"):
        response.headers["X-Frame-Options"] = "SAMEORIGIN"  # the invoice screen shows a document in a frame
    if path.startswith("/api/") and path != "/api/health":
        response.headers.setdefault("Cache-Control", "no-store")
    return response


app.include_router(auth_router)
app.include_router(clients_router)
app.include_router(company_router)
app.include_router(admin_router)
app.include_router(ai_router)
app.include_router(files_router)
app.include_router(email_inbox_router)
app.include_router(export_router)
app.include_router(demand_router)
app.include_router(demand_edit_router)
app.include_router(erp_router)
app.include_router(material_router)
app.include_router(store_router)
app.include_router(stock_router)
app.include_router(trace_router)
app.include_router(activity_router)
app.include_router(setup_router)
app.include_router(buying_rules_router)
app.include_router(autopilot_ai_router)
app.include_router(ai_models_router)
app.include_router(autopilot_router)
app.include_router(autopilot_buying_router)
app.include_router(autopilot_demand_router)
app.include_router(autopilot_receipt_router)
app.include_router(budget_router)
app.include_router(manager_router)
app.include_router(forward_buy_router)
app.include_router(close_router)
app.include_router(sod_review_router)
app.include_router(ui_router)
app.include_router(workspace_router)
app.include_router(board_router)
app.include_router(guides_router)
app.include_router(invoice_router)
app.include_router(invoice_intake_router)
app.include_router(labels_router)
app.include_router(master_router)
app.include_router(supplier_checks_router)
app.include_router(org_router)
app.include_router(mrp_router)
app.include_router(mrp_setup_router)
app.include_router(prospect_router)
app.include_router(price_router)
app.include_router(quote_router)
app.include_router(negotiation_router)
app.include_router(cost_recipe_router)
app.include_router(order_router)
app.include_router(agent_router)
app.include_router(approval_link_router)
app.include_router(approval_inbox_router)
app.include_router(supplier_controls_router)
app.include_router(supplier_link_router)
app.include_router(supplier_portal_router)
app.include_router(contract_link_router)
app.include_router(bank_details_link_router)
app.include_router(supplier_registration_router)
app.include_router(supplier_onboarding_router)
app.include_router(period_rfq_router)
app.include_router(combine_router)
app.include_router(payment_router)
app.include_router(reconciliation_router)
app.include_router(observation_router)
app.include_router(supplier_agent_router)
app.include_router(message_router)
app.include_router(service_entry_router)
app.include_router(returns_router)
app.include_router(record_history_router)
app.include_router(ui_sockets)
app.include_router(dev_switch_router)


@app.get("/api/health")
def health() -> dict[str, str]:
    """Liveness plus a check that the control database answers, and whether the app signs in without owner rights."""
    db, login = "ok", "unknown"
    try:
        with tenants.control_engine().connect() as conn:
            login = db_logins.login_kind(conn)
    except (SQLAlchemyError, db_logins.MissingAppLogin):
        db = "unreachable"
    return {"status": "ok", "database": db, "database_login": login}


class RevalidatedFiles(StaticFiles):
    """Browsers ask again on every load (a cheap 304 when unchanged), so a new release shows without a hard refresh."""

    def file_response(self, *args: Any, **kwargs: Any) -> Response:
        response = super().file_response(*args, **kwargs)
        response.headers["Cache-Control"] = "no-cache"
        return response


def mount_frontend(ui_dir: Path | None = None) -> None:
    """Serve the main app, including Configuration, from the API's own address."""
    ui_dir = ui_dir or REPO_ROOT / "ui"

    @app.get("/admin", include_in_schema=False)
    @app.get("/admin/{path:path}", include_in_schema=False)
    def admin_app(path: str = "") -> RedirectResponse:
        return RedirectResponse("/#/configuration")

    if (ui_dir / "index.html").is_file():
        app.mount("/", RevalidatedFiles(directory=ui_dir, html=True), name="ui")


mount_frontend()
