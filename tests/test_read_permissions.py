"""Who may read what (AP-01, AP-12 to AP-15): business data is readable only by roles that hold the permission it belongs
to, and a menu item is never shown to a role whose screen then refuses it.

Three things are proved here.
1. Sweep: every GET route is public by design, open to any signed-in person for a stated reason, guarded by a
   permission dependency, or guarded inside its handler (and then proved by the role test below). A new route that is
   none of these breaks the build.
2. A requester is refused on business reads outside their permissions, and the refusal is a sentence plus
   the permission code.
3. Every demo role can read what each screen of its menu reads, and the menu's `data-needs` in ui/index.html agrees with
   the router's groups (p2p.platform.permissions.SCREENS), so the two cannot drift again.
"""

import re
import uuid
from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from route_support import READS, Route, all_routes, filled
from sqlalchemy import text
from sqlalchemy.orm import Session

from p2p.main import app
from p2p.platform import permissions, routing, tenants, users
from p2p.platform.tokens import create_access_token

PASSWORD = "correct horse battery"
ROOT = Path(__file__).resolve().parents[1]
client = TestClient(app, raise_server_exceptions=False)

# ---- the three allow lists ---------------------------------------------------------------------------------------

PUBLIC = {  # answered without signing in
    "/api/health": "liveness",
    "/approve/{token}": "the approval email's signed link; the token is the credential",
    "/approve-order/{token}": "the order approval email's signed link; the token is the credential",
    "/supplier/{token}": "the supplier's signed link",
    "/supplier/{token}/pdf": "the supplier's signed link",
    "/contract/{token}": "the supplier's signed link",
    "/bank-details/{token}": "the supplier's signed link to give new bank details after a returned payment",
    "/confirm-service/{token}": "the requester's signed link",
    "/supplier-registration/{token}": "the invited supplier's signed registration link (wave 4); the token is the credential",
    "/api/supplier-registration/{token}": "the registration form's data on the same signed link (one company, one invitation)",
    "/api/dev/companies": "development switcher: refused unless the dev super admin is on (platform/dev_switch.py)",
    "/api/dev/companies/{slug}/users": "development switcher",
    "/api/dev/emails": "development switcher",
    "/api/dev/emails/{message_id}": "development switcher",
    "/admin": "the admin app's page files; its data comes from the API behind the same sign-in",
    "/admin/{path:path}": "the admin app's page files",
    "/api/supplier-portal/rfqs": "the supplier portal: the supplier's own session is the credential (authenticate)",
    "/api/supplier-portal/rfqs/{no}": "the supplier portal session",
    "/api/supplier-portal/rfqs/{no}/quote-form": "the supplier portal session and the invitation to that quotation request",
    "/api/supplier-portal/rfqs/{no}/pdf": "the supplier portal session and the invitation to that quotation request",
    "/api/supplier-portal/counter-offer/{token}": "a signed redirect to the supplier portal, which still requires sign-in",
    "/api/supplier-portal/rfqs/{no}/quotes/{quote_no}/source": "the supplier portal session and submitted quote owner",
    "/api/supplier-portal/quotes/{draft_id}": "the supplier portal session",
    "/api/supplier-portal/orders": "the supplier portal session",
    "/api/supplier-portal/work": "the supplier portal session (the supplier's own open work)",
    "/api/supplier-portal/orders/{no}": "the supplier portal session",
    "/api/supplier-portal/orders/{no}/invoices": "the supplier portal session and the order's own supplier",
    "/api/supplier-portal/orders/{no}/versions/{version}/pdf": "the supplier portal session",
    "/api/supplier-portal/payments": "the supplier portal session",
    "/api/supplier-portal/payments/summary": "the supplier portal session",
    "/api/supplier-portal/details": "the supplier portal session",
    "/api/supplier-portal/dashboard": "the supplier portal session",
    "/api/supplier-portal/dashboard/{section}": "the supplier portal session",
    "/api/supplier-portal/messages": "messages for the signed-in supplier, with codes restricted to their recipient",
    "/api/supplier-portal/messages/{email_id}": "the supplier session and message recipient",
    "/api/supplier-portal/messages/{email_id}/thread": "the supplier session and message recipient",
    "/api/supplier-portal/messages/{email_id}/attachments/{file_id}": "the supplier session and message recipient",
}

SIGNED_IN = {  # any signed-in person: their own things, labels and reference data every screen needs to draw
    "/api/auth/me": "who the person is and what they hold",
    "/api/settings": "display preferences (currency, focus mode, assistant on or off); no business data",
    "/api/notifications": "the person's own notifications",
    "/api/notifications/unread-count": "the person's own count",
    "/api/emails": "emails addressed to the signed-in user",
    "/api/emails/{email_id}": "an email addressed to the signed-in user",
    "/api/emails/{email_id}/attachments/{file_id}": "an attachment on the signed-in user's email",
    "/api/briefing": "the person's own signals; the company spend is added only for those who work the flow",
    "/api/dashboard": "request counts for everyone; orders, spend and invoices only for those who work the flow",
    "/api/me/deputies": "the person's own deputies (its own guard: only those who approve may name one)",
    "/api/search": "finds only document numbers and suppliers the caller may read",
    "/api/workspace": "what needs this person, built from their own roles",
    "/api/approvals": "the decisions waiting for this person (their own inbox)",
    "/api/approvals/count": "the length of this person's own inbox",
    "/api/approvals/decision/{type_key}/{ref}": "a decision in this person's own inbox; 404 for any other",
    "/api/workspace/board/{board}": "the person's home board; each figure only where their own permissions reach",
    "/api/decisions": "what waits for this person's decision",
    "/api/exceptions": "stuck things, narrowed to what the person's permissions reach",
    "/api/alerts": "the open alerts for the person's own roles",
    "/api/guides": "the help pages; instructions, not company data",
    "/api/guides/{slug}": "a help page",
    "/api/labels": "the company's words for its terms",
    "/api/payment-terms": "reference list for forms",
    "/api/regions": "reference list for forms",
    "/api/services/to-confirm": "the services this person asked for (their own)",
    "/api/company/state": "the company's state banner; its history only for those who may read it",
    "/api/admin/proposals": "only the proposals that ask for a permission the person holds",
}

HANDLER_GUARDED = {  # no permission dependency: the handler or its service asks, and a requester is refused below
    "/api/company/readiness": "need_any in the handler",
    "/api/setup/capabilities": "need_any in the handler",
    "/api/setup/ai-cost": "need_any in the handler",
    "/api/files/{file_id}": "the uploader, or a reader of the screen the document belongs to (files.DOCUMENT_SCREEN)",
    "/api/export/{name}": "the list's own screen group (export_api.SCREEN_OF) or its service's check",
    "/api/demand/changes": "need_any in the handler",
    "/api/supply-risks": "need_any in the handler",
    "/api/invoices/{no}/price-variance": "an invoice permission, or the buyer who may decide the invoice's price hold",
    "/api/setup/checklist": "setup readers only",
    "/api/setup/profiles": "setup readers only",
    "/api/forward-buys": "need_any in the handler",
    "/api/forward-buys/{fid}": "need_any in the handler",
    "/api/trail": "the whole trail needs a deciding role; one chat session is its owner's",
    "/api/cases/{task_id}/candidates": "the case's assignee, those above them, or an auditor",
    "/api/invoices": "invoices.can_read",
    "/api/invoices/{no}": "invoices.can_read, which also admits a bill's own authoriser",
    "/api/invoices/{no}/timeline": "invoices.can_read, checked in the handler",
    "/api/invoice-drafts": "need_any in the handler",
    "/api/invoice-drafts/{draft_id}": "need_any in the handler",
    "/api/reviews": "price reviewers only",
    "/api/invoices/{no}/diagnosis": "invoice.match or invoice.approve, checked in the handler",
    "/api/payment-runs/due": "payment.view or payment.approve, checked in the handler",
    "/api/payment-runs/to-pay": "payment.view or payment.approve, checked in the handler",
    "/api/supplier-bank-changes": "payment.view or payment.approve, checked in the handler",
    "/api/payment-runs": "payment.view or payment.approve, checked in the handler",
    "/api/payment-runs/{no}": "payment.view or payment.approve, or the run's own approver",
    "/api/payment-runs/{no}/timeline": "the run's own page rule (payment_api._may_read), checked in the handler",
    "/api/tds/monthly": "tds.confirm or payment.view, checked in the handler",
    "/api/advances": "payment.view or payment.approve, checked in the handler",
    "/api/reconciliation/received-not-invoiced": "need_any in the handler",
    "/api/reconciliation/msme": "need_any in the handler",
    "/api/reconciliation/counts": "need_any in the handler",
    "/api/reconciliation/vendor-statements/template": "need_any in the handler",
    "/api/reconciliation/vendor-statements": "need_any in the handler",
    "/api/reconciliation/vendor-statements/{statement_id}": "need_any in the handler",
    "/api/reconciliation/bank-lines": "payment.view or payment.propose, checked in the handler",
    "/api/reconciliation/bank-lines/matched": "payment.view or payment.propose, checked in the handler",
    "/api/reconciliation/status": "need_any in the handler",
    "/api/reconciliation/msme/year-end": "need_any in the handler",
    "/api/reconciliation/msme/year-end-banner": "need_any in the handler",
    "/api/recovery-claims": "invoice.view or po.create, checked in the handler",
    "/api/records/{kind}/{no:path}/activity": "the requested record's read permission, checked in the handler",
    "/api/trace/tree/{no}": "the rule of the document's own page (doc_tree.PageAccess), checked in the handler",
}


def _reads() -> list[Route]:
    return [r for r in all_routes() if r.method in READS]


def test_every_get_route_is_public_open_to_signed_in_people_or_asks_for_a_permission() -> None:
    unknown = [
        r.key
        for r in _reads()
        if not (r.guards or r.path in PUBLIC or r.path in SIGNED_IN or r.path in HANDLER_GUARDED)
    ]
    assert unknown == [], (
        "These GET routes check nothing but that the person is signed in. Guard each with "
        "Depends(require(...)) or reads(...), or add it to the right list in this test with the reason: " + str(unknown)
    )


def test_the_allow_lists_name_only_routes_that_exist() -> None:
    paths = {r.path for r in _reads()}
    stale = [p for allow in (PUBLIC, SIGNED_IN, HANDLER_GUARDED) for p in allow if p not in paths]
    assert stale == []


def test_observation_routes_require_their_read_permissions() -> None:
    guards = {route.path: set(route.guards) for route in _reads()}
    assert guards["/api/trace/{no}"] == {"track.view"}
    assert guards["/api/track"] == {"track.view"}
    assert guards["/api/track/{no}"] == {"track.view"}
    assert guards["/api/track/{no}/document"] == {"track.view"}
    assert guards["/api/reports/{name}"] == {"reports.view"}
    assert guards["/api/read-only/stock"] == {"plant_operations.view"}
    assert guards["/api/read-only/inbound"] == {"plant_operations.view"}
    assert guards["/api/read-only/commitments"] == {"commitments.view"}


def test_a_route_is_on_one_allow_list_and_a_guarded_route_is_on_none() -> None:
    lists = [set(PUBLIC), set(SIGNED_IN), set(HANDLER_GUARDED)]
    assert sum(len(a & b) for i, a in enumerate(lists) for b in lists[i + 1 :]) == 0
    guarded_but_listed = [r.key for r in _reads() if r.guards and (r.path in SIGNED_IN or r.path in PUBLIC)]
    assert guarded_but_listed == []


# ---- a company with one person per role --------------------------------------------------------------------------


class Company:
    def __init__(self, slug: str) -> None:
        self.slug = slug
        self.headers: dict[str, dict[str, str]] = {}
        self.held: dict[str, set[str]] = {}

    def add(self, name: str, role: str, *only: str) -> None:
        """A person with a role; or, given `only`, with a role the company made for itself that grants just those."""
        uid = users.create_user(
            self.slug,
            f"{name.lower()}.{uuid.uuid4().hex[:6]}@x.example",
            PASSWORD,
            name,
            role,
        )
        with Session(routing.engine_for(self.slug)) as db:
            if only:
                role = f"only-{name.lower()}"
                db.execute(text("delete from user_role where user_id = :u"), {"u": uid})
                db.execute(
                    text("insert into user_role (user_id, role) values (:u, :r)"),
                    {"u": uid, "r": role},
                )
                for action in only:
                    db.execute(
                        text("insert into role_permission (role, action) values (:r, :a)"),
                        {"r": role, "a": action},
                    )
                db.commit()
            self.held[name] = set(permissions.granted(db, uid))
        self.headers[name] = {"Authorization": f"Bearer {create_access_token(uid, self.slug, role)}"}

    def get(self, who: str, path: str) -> int:
        return client.get(path, headers=self.headers[who]).status_code


@pytest.fixture(scope="module")
def company(control_db: str) -> Iterator[Company]:
    slug = "rp" + uuid.uuid4().hex[:8]
    assert tenants.create_tenant(slug, load_reference=False).ok
    found = Company(slug)
    try:
        for role in users.ROLES:
            found.add(role, role)
        found.add("BookOnly", "Requester", "invoice.book")
        with Session(routing.engine_for(slug)) as db:
            db.execute(
                text("insert into supplier (code, legal_name, status) values ('S-RP1', 'Reads Supplier', 'active')")
            )
            db.commit()
        yield found
    finally:
        routing.clear_engine_cache()
        tenants.drop_tenant(slug)


def test_a_requester_is_refused_on_every_business_read(company: Company) -> None:
    mine = company.held["Requester"]
    assert mine == {
        "request.allocate",
        "request.cancel_own",
        "request.create",
        "request.submit",
        "request.view_own",
        "track.view",
    }
    open_to_all = set(PUBLIC) | set(SIGNED_IN)
    wrong = []
    for route in _reads():
        if route.path in open_to_all:
            continue
        status = company.get("Requester", filled(route.path))
        if route.guards:
            allowed = bool(mine & set(route.guards))
            if allowed == (status == 403):
                wrong.append(f"{route.key} -> {status} (guards {route.guards[:2]}...)")
        elif status != 403 and not (status == 404 and "{" in route.path):  # a record is looked up before it is judged
            wrong.append(f"{route.key} -> {status} (handler guarded)")
    assert wrong == []


@pytest.mark.parametrize(
    ("path", "words"),
    [
        ("/api/vendors", "see suppliers"),
        ("/api/purchase-orders", "see purchase orders"),
        ("/api/contracts", "see rate contracts"),
        ("/api/kpis", "key figures"),
    ],
)
def test_the_four_gaps_the_audit_found_are_closed_and_say_why(company: Company, path: str, words: str) -> None:
    refused = client.get(path, headers=company.headers["Requester"])
    body = refused.json()
    assert refused.status_code == 403
    assert words in body["detail"] and "administrator" in body["detail"]  # a sentence a person understands
    assert re.fullmatch(r"[a-z_]+\.[a-z_]+", body["permission"])  # the code is kept apart, for the administrator


def test_a_requester_gets_no_money_from_the_dashboard_or_the_briefing(
    company: Company,
) -> None:
    dash = client.get("/api/dashboard", headers=company.headers["Requester"]).json()
    assert dash["company_figures"] is False
    assert not {"total_po_value", "spend_by_category", "paid_total", "vendors"} & set(dash)
    brief = client.get("/api/briefing", headers=company.headers["Requester"]).json()
    assert brief["total_spend"] is None
    assert client.get("/api/search?q=a", headers=company.headers["Requester"]).json() == []


def test_a_requester_with_no_decisions_gets_an_empty_history(company: Company) -> None:
    history = client.get("/api/decisions/mine", headers=company.headers["Requester"])
    assert history.status_code == 200
    assert history.json() == {"items": [], "next_offset": None}


def test_a_buyer_sees_supplier_names_and_a_picker_role_sees_only_names_and_status(
    company: Company,
) -> None:
    full = client.get("/api/vendors?status=active", headers=company.headers["Buyer"]).json()
    assert full and "total_spend" in full[0] and "email" in full[0]
    picker = client.get("/api/vendors?status=active", headers=company.headers["AP"]).json()
    assert picker and set(picker[0]) <= {"id", "name", "status", "active", "prospect"}
    assert client.get("/api/vendors/S-RP1", headers=company.headers["AP"]).status_code == 403  # the record is not
    assert client.get("/api/vendors/S-RP1/profile", headers=company.headers["Requester"]).status_code == 403


# ---- the menu and the router agree -------------------------------------------------------------------------------

NAV = re.compile(r'data-route="([\w-]+)"[^>]*?data-needs="([^"]+)"')
SCREEN_READS = {  # what each screen reads when it opens
    "requisitions": ["/api/requisitions"],
    "rfqs": ["/api/rfqs"],
    "purchase-orders": ["/api/purchase-orders"],
    "contracts": ["/api/contracts"],
    "inventory": ["/api/inventory", "/api/inventory/batches", "/api/inventory/holds"],
    "shortages": ["/api/shortages"],
    "store-check": ["/api/store-checks"],
    "material-requests": ["/api/material-requests"],
    "receiving": ["/api/receiving/waiting", "/api/receipts"],
    "returns": ["/api/returns"],
    "receive-without-order": ["/api/unordered-receipts"],
    "invoices": ["/api/invoices"],
    "payments": ["/api/payment-runs", "/api/payment-runs/due"],
    "reconciliation": ["/api/reconciliation/received-not-invoiced"],
    "control-tower": ["/api/control-tower", "/api/kpis"],
    "vendors": ["/api/vendors"],
    "items": ["/api/masters/items"],
    "locations": ["/api/masters/locations"],
    "boms": ["/api/bom"],
    "mrp": ["/api/mrp/runs"],
    "demand": ["/api/demand/imports"],
    "plan-tracker": ["/api/trace/plan"],
    "trail": ["/api/trail"],
    # "close" is left out: its tabs each ask for their own permission and the screen checks Auth.can per tab
}
# The menu item and the screens' group that must hold the same people (the group may add auditors and the people whose
# own screens read the same data, never fewer).
NAV_GROUP = {
    "requisitions": "requests",
    "rfqs": "quotations",
    "purchase-orders": "orders",
    "contracts": "contracts",
    "inventory": "stock",
    "receiving": "receiving",
    "receive-without-order": "unordered",
    "invoices": "invoices",
    "payments": "payments",
    "control-tower": "control_tower",
    "vendors": "suppliers",
    "plan-tracker": "plan",
    "trail": "trail",
}


def _menu() -> dict[str, set[str]]:
    html = (ROOT / "ui" / "index.html").read_text(encoding="utf-8")
    return {route: set(needs.split()) for route, needs in NAV.findall(html)}


def test_the_menu_item_and_the_router_group_name_the_same_permissions() -> None:
    menu = _menu()
    for route, group in NAV_GROUP.items():
        assert route in menu, f"{route} has no data-needs in ui/index.html"
        missing = menu[route] - set(permissions.SCREENS[group])
        assert missing == set(), f"the menu shows {route} to {missing}, whom the router refuses"
    for route, group in (
        ("invoices", permissions.INVOICES),
        ("payments", permissions.PAYMENTS),
    ):
        assert menu[route] == set(group), f"{route}: the menu and the permission group differ"


@pytest.mark.parametrize("role", users.ROLES)
def test_a_role_can_read_everything_each_screen_of_its_menu_reads(company: Company, role: str) -> None:
    held = company.held[role]
    refused = []
    for route, needs in _menu().items():
        if not held & needs:
            continue
        for path in SCREEN_READS.get(route, []):
            status = company.get(role, path)
            if status in (401, 403):
                refused.append(f"{role} sees {route} but {path} says {status}")
    assert refused == []


def test_a_person_who_may_only_book_invoices_can_open_the_invoices_they_book(
    company: Company,
) -> None:
    """AP-12: the menu shows Invoices for invoice.book alone, so the list and an invoice must open for it."""
    assert company.held["BookOnly"] == {"invoice.book"}
    assert company.get("BookOnly", "/api/invoices") == 200
    assert company.get("BookOnly", "/api/invoices/INV-X") == 404  # not 403
    assert company.get("BookOnly", "/api/contracts") == 403


def test_a_requester_reads_the_places_and_the_stock_a_request_form_draws(company: Company) -> None:
    assert company.get("Requester", "/api/masters/locations") == 200
    assert company.get("Requester", "/api/inventory?location=WH-X") == 200


def test_a_buyer_opens_the_stock_screen_in_full(company: Company) -> None:
    """AP-13: a buyer sees Stock through replenishment.run, so batches and holds do not refuse."""
    for path in ("/api/inventory", "/api/inventory/batches", "/api/inventory/holds"):
        assert company.get("Buyer", path) == 200, path


def test_an_approver_cannot_read_the_bank_lines_the_payments_screen_offers(
    company: Company,
) -> None:
    """AP-14: payment.approve opens Payments but the bank lines are payment.view or payment.propose. The screen has to
    leave that tab out for this person (it can read `can_import_statement` and the person's permissions)."""
    assert company.get("Approver", "/api/payment-runs") == 200
    assert company.get("Approver", "/api/reconciliation/bank-lines") == 403
    assert company.get("Finance", "/api/reconciliation/bank-lines") == 200


def test_the_administrator_reads_the_whole_flow_and_a_planner_does_not(
    company: Company,
) -> None:
    for path in (
        "/api/purchase-orders",
        "/api/rfqs",
        "/api/receipts",
        "/api/returns",
        "/api/kpis",
    ):
        assert company.get("Admin", path) == 200, path
        assert company.get("Planner", path) == 403, path


def test_a_company_never_reads_another_companys_suppliers(control_db: str, company: Company) -> None:
    """Tenant isolation is untouched by the permission check: the same role in another company sees its own rows."""
    other = "rq" + uuid.uuid4().hex[:8]
    assert tenants.create_tenant(other, load_reference=False).ok
    try:
        stranger = users.create_user(other, f"buyer.{other}@y.example", PASSWORD, "Elsewhere Buyer", "Buyer")
        header = {"Authorization": f"Bearer {create_access_token(stranger, other, 'Buyer')}"}
        mine = client.get("/api/vendors", headers=company.headers["Buyer"]).json()
        theirs = client.get("/api/vendors", headers=header)
        assert theirs.status_code == 200 and theirs.json() == []
        assert any(v["id"] == "S-RP1" for v in mine)
    finally:
        routing.clear_engine_cache()
        tenants.drop_tenant(other)


def test_a_signed_out_request_is_refused_on_every_api_read() -> None:
    open_ones = set(PUBLIC)
    leaks = [
        r.key
        for r in _reads()
        if r.path.startswith("/api/") and r.path not in open_ones and client.get(filled(r.path)).status_code != 401
    ]
    assert leaks == []
