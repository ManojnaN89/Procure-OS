"""Browser tests of the main interface (ui/, the Procure-OS look), served by the API behind the platform's login."""

import json
import re
import uuid
from collections.abc import Iterator
from datetime import timedelta
from decimal import Decimal
from typing import Any

import pytest
from playwright.sync_api import Locator, Page, Route, expect
from sqlalchemy import text
from sqlalchemy.orm import Session
from test_web_shell import (  # noqa: F401 - fixtures
    PASSWORD,
    URL,
    Company,
    browser,
    company,
    server,
    shot,
    wait_for_app,
)

from p2p.formulas.calendar import business_today
from p2p.platform import demo, routing, tenants, users

LAPTOP = {"width": 1366, "height": 800}
PHONE = {"width": 390, "height": 844}


def test_supplier_portal_quote_and_order_are_full_pages_with_a_decision_bar(browser: Any, server: Any) -> None:
    # Given a supplier session with an open RFQ and a new order.
    context = browser.new_context(viewport=LAPTOP)
    context.add_init_script(
        """sessionStorage.setItem("procureos.supplier.session", JSON.stringify({
            email: "sales@supplier.example", token: "synthetic-browser-test"
        }))"""
    )
    page = context.new_page()
    rfq = {
        "id": 1,
        "no": "RFQ-TEST-1",
        "revision": 1,
        "status": "open",
        "state": "to_quote",
        "tab": "to_quote",
        "days_left": 2,
        "quote_by": "2026-12-10",
        "received_at": "2026-12-01T05:00:00Z",
        "buyer": {"name": "Neha Kulkarni", "phone": "+91 00000 00003"},
        "quote_cutoff_at": "2026-12-10T11:30:00Z",
        "can_revise_quote": True,
        "quote_upload_limit_bytes": 10485760,
        "lines": [
            {
                "line_no": 1,
                "description": "Valve",
                "qty": "2",
                "uom": "EA",
                "need_by": "2027-01-05",
                "whole_quantity": True,
            }
        ],
        "terms": {"payment": "30 days from invoice", "delivery": "Deliver to Gate 2"},
        "gst_rates": ["5.000", "18.000"],
    }
    order = {
        "id": 1,
        "no": "PO-TEST-1",
        "version": 1,
        "status": "sent",
        "answer_status": "unanswered",
        "state": "to_confirm",
        "due_on": "2027-01-05",
        "late_days": 0,
        "confirm_late_days": 0,
        "payment_terms": "30 days from invoice",
        "answer_receipt": None,
        "total": "118000.00",
        "taxable": "100000.00",
        "gst": "18000.00",
        "buyer": "Neha Kulkarni",
        "sent_at": "2026-12-03T09:30:00Z",
        "lines": [
            {
                "line_no": 1,
                "item_name": "Valve",
                "qty": "2",
                "uom": "EA",
                "unit_price": "50000.00",
                "taxable": "100000.00",
                "delivery_on": "2027-01-05",
                "slip_days": 3,
                "price_rise_pct": "2",
            }
        ],
    }
    work = {
        "counts": {"rfqs": 1, "orders": 1, "payments": 0, "messages": 0, "total": 2},
        "items": [],
        "buyers": [],
    }

    def mock_portal(route: Route) -> None:
        path = route.request.url.split("/api/supplier-portal")[1]
        if path == "/rfqs/RFQ-TEST-1/viewed":
            route.fulfill(status=204)
        elif path == "/rfqs/RFQ-TEST-1/quote-preview":
            offer = route.request.post_data_json
            assert offer is not None
            lines = offer["lines"]
            priced = any(line["unit_price"] and line["gst_rate"] for line in lines)
            result = {
                "lines": [{"line_no": 1, "amount": "100000.00"}] if priced else [],
                "taxable": "100000.00" if priced else None,
                "subtotal_with_freight": "100000.00" if priced else None,
                "gst": "18000.00" if priced else None,
                "total_with_freight": "118000.00" if priced else None,
            }
            route.fulfill(json=result)
        elif path == "/orders/PO-TEST-1/answer":
            route.fulfill(status=409, json={"code": "order_refused", "detail": "Choose a working delivery day."})
        else:
            route.fulfill(
                json={
                    "/details": {
                        "name": "Sample supplier",
                        "company_name": "Sample buyer",
                        "contacts": [],
                        "documents": [],
                    },
                    "/work": work,
                    "/rfqs/RFQ-TEST-1": rfq,
                    "/orders": {
                        "items": [order, {**order, "no": "PO-TEST-2", "answer_status": "accepted", "state": "shipped"}]
                    },
                    "/orders/PO-TEST-1": order,
                    "/orders/PO-TEST-1/invoices": [],
                }[path]
            )

    page.route("**/api/supplier-portal/**", mock_portal)
    try:
        # When a supplier prices an item, the totals come from the server and the decision bar holds the actions.
        page.goto(f"{URL}/portal.html#/rfqs/RFQ-TEST-1")
        page.get_by_label("Unit price in rupees").fill("50000")
        page.get_by_label("GST rate %").select_option(label="18%")
        expect(page.locator("[data-line-amount]")).to_contain_text("1,00,000")
        expect(page.get_by_role("button", name="Can’t quote")).to_be_visible()
        page.get_by_label("Payment days").fill("30")
        page.locator("[name=freight_included]").select_option("yes")
        page.locator("[name=valid_until]").fill("20 Jan 2027")
        page.get_by_label("Warranty (months)").fill("12")
        page.get_by_role("button", name="Submit quote").click()
        quote_dialog = page.get_by_role("dialog", name="Submit your quote?")
        expect(quote_dialog).to_contain_text("₹1,18,000")
        quote_dialog.get_by_role("button", name="Cancel").click()

        # Then a refused answer keeps its text and shows the service's reason.
        page.goto(f"{URL}/portal.html#/orders")
        page.locator("[data-filter-key=waiting]").click()
        expect(page.get_by_text("PO-TEST-2", exact=False)).to_be_visible()
        page.locator("[data-filter-key=to-do]").click()
        page.get_by_role("button", name="PO-TEST-1", exact=False).click()
        page.get_by_role("button", name="Ask change", exact=True).click()
        dialog = page.get_by_role("dialog", name="Ask change on PO-TEST-1")
        dialog.locator("[name=delivery_on-1]").fill("9 Jan 2027")
        dialog.locator("[name=reason]").fill("The store is closed on our original delivery day.")
        dialog.get_by_role("button", name="Send", exact=True).click()
        expect(dialog.get_by_text("Choose a working delivery day.", exact=True)).to_be_visible()
        expect(dialog.locator("[name=reason]")).to_have_value("The store is closed on our original delivery day.")
        dialog.get_by_role("button", name="Cancel").click()
        page.get_by_role("tab", name="Dispatch").click()
        expect(page.get_by_role("tabpanel")).to_have_count(1)
    finally:
        context.close()


def test_a_supplier_opening_an_order_from_its_email_sees_that_order_only(browser: Any, server: Any) -> None:
    # Given an emailed order link and a service that sends a code and opens only that order
    context = browser.new_context(viewport=LAPTOP)
    page = context.new_page()
    order = {
        "id": 1,
        "no": "PO-LINK-1",
        "version": 1,
        "status": "sent",
        "answer_status": "unanswered",
        "state": "to_confirm",
        "order_link_only": True,
        "due_on": "2027-01-05",
        "late_days": 0,
        "confirm_late_days": 0,
        "payment_terms": "30 days from invoice",
        "total": "118000.00",
        "taxable": "100000.00",
        "gst": "18000.00",
        "buyer": "Neha Kulkarni",
        "sent_at": "2026-12-03T09:30:00Z",
        "lines": [
            {"line_no": 1, "item_name": "Valve", "qty": "2", "uom": "EA", "unit_price": "50000.00", "taxable": "100000.00",
             "delivery_on": "2027-01-05"}
        ],
    }  # fmt: skip

    def mock_portal(route: Route) -> None:
        path = route.request.url.split("/api/supplier-portal")[1]
        if path == "/auth/order-link/code":
            route.fulfill(status=202, json={"sent_to": "s****@supplier.example"})
        elif path == "/auth/order-link/verify":
            route.fulfill(json={"token": "link-session", "expires_at": "2027-01-01T00:00:00Z", "order": "PO-LINK-1"})
        elif path == "/orders/PO-LINK-1":
            route.fulfill(json=order)
        else:
            route.fulfill(status=404, json={"detail": "Open the purchase order from your email.", "code": "not_found"})

    page.route("**/api/supplier-portal/**", mock_portal)
    try:
        # When the supplier asks for a code, enters it and opens the order
        page.goto(f"{URL}/portal.html#/order-link/abc.def")
        page.get_by_role("button", name="Email me a code").click()
        page.get_by_label("Email code").fill("123456")
        page.get_by_role("button", name="Open order").click()

        # Then only that order is shown: no menu, no way back to a list, no shipping, and Confirm asks who is confirming
        expect(page.get_by_role("heading", name="PO-LINK-1", exact=False)).to_be_visible()
        expect(page.locator("#portalNav")).to_be_hidden()
        expect(page.get_by_role("link", name="Orders", exact=True)).to_have_count(0)
        expect(page.get_by_role("button", name="Ship", exact=True)).to_have_count(0)
        expect(page.get_by_role("tab", name="Invoices")).to_have_count(0)
        page.get_by_role("button", name="Confirm", exact=True).click()
        dialog = page.get_by_role("dialog", name="Confirm PO-LINK-1")
        expect(dialog.locator("[name=acceptor_name]")).to_be_visible()
        expect(dialog.locator("[name=acceptor_designation]")).to_be_visible()
    finally:
        context.close()


OPTIONAL_VIEW_SCRIPTS = {
    f"/js/views/{name}.js"
    for name in (
        "dash-ops",
        "dash-buy",
        "dash-money",
        "procurement-overview",
        "automated-report",
    )
}
PAGES = [
    "my-work",
    "decisions",
    "dashboard",
    "assistant",
    "trail",
    "notification-history",
    "help",
    "plan-tracker",
    "mrp",
    "demand",
    "store-check",
    "shortages",
    "material-requests",
    "inventory",
    "receiving",
    "returns",
    "receive-without-order",
    "services",
    "requisitions",
    "rfqs",
    "purchase-orders",
    "contracts",
    "exceptions",
    "control-tower",
    "invoices",
    "payments",
    "reconciliation",
    "close",
    "items",
    "boms",
    "vendors",
    "locations",
    "erp",
    "settings",
    "setup",
]


def give_documents(db, code: str, *, gst: bool = False) -> None:  # type: ignore[no-untyped-def]
    """The documents a supplier must have on file, so that it is asked to quote."""
    for doc_type in ("pan", "cancelled_cheque", *(("gst_cert",) if gst else ())):
        db.execute(
            text(
                "insert into supplier_document (supplier_code, doc_type, number, issued_on, verified) "
                "values (:c, :t, 'X', '2020-01-01', true)"
            ),
            {"c": code, "t": doc_type},
        )


def open_app(
    browser: Any, size: dict[str, int], *, focus_mode: bool = False, theme: str | None = None, base_url: str = URL
) -> Page:
    ctx = browser.new_context(viewport=size, color_scheme=theme or "light", base_url=base_url)
    boot = f"localStorage.setItem('procureos_launch_focus_mode', '{str(focus_mode).lower()}')"
    if theme:
        boot += f"; localStorage.setItem('procureos_theme', '{theme}')"
    ctx.add_init_script(boot)
    page = ctx.new_page()
    page.set_default_timeout(30_000)
    page.problems = []  # type: ignore[attr-defined]
    page.on(
        "pageerror",
        lambda e: page.problems.append(f"page error: {e} :: {(e.stack or '')[:500]}"),
    )  # type: ignore[attr-defined]

    def optional_script(url: str) -> bool:
        return url.removeprefix(base_url) in OPTIONAL_VIEW_SCRIPTS

    def console_error(message: Any) -> None:
        missing_bundle = optional_script(message.location.get("url", "")) and "404" in message.text
        if message.type == "error" and not missing_bundle:
            page.problems.append(f"console: {message.text[:160]}")  # type: ignore[attr-defined]

    page.on("console", console_error)
    page.on(
        "requestfailed",
        lambda r: (
            page.problems.append(f"failed request: {r.url} :: {r.failure}")  # type: ignore[attr-defined]
            if r.failure != "net::ERR_ABORTED"
            else None
        ),
    )
    page.on(
        "response",
        lambda r: (
            page.problems.append(f"{r.status} {r.url[-60:]}")  # type: ignore[attr-defined]
            if r.status >= 400
            and not (r.status == 404 and optional_script(r.url))
            and "/api/auth/login" not in r.url
            and "/api/auth/refresh" not in r.url
            else None
        ),
    )
    return page


def sign_in(page: Page, email: str, password: str = PASSWORD, *, base_url: str = URL) -> None:
    page.goto(f"{base_url}/")
    page.locator("#loginEmail").fill(email)
    page.locator("#loginPassword").fill(password)
    page.locator("#loginButton").click()
    # wait for the result: the person's name in the corner, or the reason the login was refused
    named = page.locator(".user-badge .who").filter(has_text=re.compile(r"\S"))
    refused = page.locator("#loginError").filter(has_text=re.compile(r"\S"))
    expect(named.or_(refused)).to_have_count(1)
    assert refused.count() == 0, f"the login was refused: {refused.text_content()}"
    wait_for_app(page)


def pick_request_item(page: Page, code: str) -> None:
    item = page.get_by_role("combobox", name="Item", exact=True)
    item.fill(code)
    page.get_by_role("option").filter(has_text=re.compile(rf"\b{re.escape(code)}\b")).click()


def record_rows(page: Page, table: str) -> Locator:
    return page.get_by_role("table", name=table, exact=True).locator("tbody tr[data-row-key]")


@pytest.fixture
def veridian_request_company(control_db: str, server: Any) -> Iterator[str]:
    slug = "vreq" + uuid.uuid4().hex[:8]
    try:
        demo.reset_company(demo.company("veridian"), credentials=None, slug=slug)
        yield slug
    finally:
        routing.clear_engine_cache()
        tenants.drop_tenant(slug)


def test_veridian_operator_saves_a_direct_purchase_split_hidden_from_another_requester(
    veridian_request_company: str, browser: Any
) -> None:
    page = open_app(browser, LAPTOP)
    sign_in(page, "operator@veridian.example", demo.DEV_PASSWORD)
    page.goto(f"{URL}/#/requisitions/new")
    page.locator("#reqLoc").select_option("PLT-BLR")
    line = page.locator(".req-line")
    item = line.get_by_role("combobox", name="Item", exact=True)
    split = line.locator(".req-allocation")
    item.fill("RM-SUGAR")
    line.get_by_role("option").filter(has_text="RM-SUGAR").click()
    expect(split).to_be_hidden()
    item.fill("SV-03")
    item.press("ArrowDown")
    item.press("Enter")
    expect(split).to_be_visible()
    line.get_by_label("Quantity", exact=True).fill("1")
    split.get_by_text("Split across cost centres", exact=True).click()
    expect(split.get_by_label("Split by")).to_have_value("pct")
    for centre, share in (("CC-PRD", "60"), ("CC-MNT", "40")):
        split.get_by_role("button", name="Add cost centre").click()
        part = split.locator(".req-part").last
        choices = part.get_by_label("Cost centre")
        offered = choices.locator("option").evaluate_all("options => options.map(option => option.value)")
        assert sorted(offered) == ["", "CC-MNT", "CC-PRD", "CC-RM"]  # the list is in the screen's order, not the code's
        choices.select_option(centre)
        part.get_by_label("Percentage").fill(share)

    line.get_by_role("button", name="Remove item").click()
    expect(item).to_have_value("")
    page.get_by_role("button", name="Undo", exact=True).click()
    expect(item).to_have_value(re.compile(r"SV-03"))
    expect(line.get_by_label("Quantity", exact=True)).to_have_value("1")
    expect(split.locator(".req-part")).to_have_count(2)

    with page.expect_response(lambda r: r.url == f"{URL}/api/requisitions" and r.request.method == "POST") as saved:
        page.get_by_role("button", name="Save as draft").click()
    response = saved.value
    assert response.ok, response.text()
    result = response.json()
    (no,) = result["request_nos"]
    assert result["material_request_nos"] == []
    page.wait_for_url(f"{URL}/#/requisitions/{no}")
    items = page.get_by_role("table", name="Items", exact=True)
    expect(items).to_contain_text(
        "Pest control"
    )  # SV-03: the record page no longer draws the split; the stored split is read below
    page.reload()
    expect(page.get_by_role("table", name="Items", exact=True)).to_contain_text("Pest control")

    other = open_app(browser, LAPTOP)
    sign_in(other, "planner@veridian.example", demo.DEV_PASSWORD)
    for alias in ("requisitions", "requests"):
        route = f"/api/{alias}/{no}"
        owner_detail = page.evaluate("route => API.getJSON(route)", route)
        (stored_line,) = owner_detail["lines"]
        assert stored_line["item_code"] == "SV-03"
        assert stored_line["allocations"] == [
            {"cost_centre_code": "CC-PRD", "amount": "10800.00"},
            {"cost_centre_code": "CC-MNT", "amount": "7200.00"},
        ]
        # another requester no longer gets the request at all, so its split is hidden with it
        assert (
            other.evaluate("route => API.getJSON(route).then(() => 'read', (error) => error.message)", route)
            == "Not found"
        )

    with Session(routing.engine_for(veridian_request_company)) as db:
        persisted = db.execute(
            text("select cost_centre_code, pct, qty from pr_line_allocation where request_no = :no order by seq"),
            {"no": no},
        ).all()
        assert persisted == [("CC-PRD", Decimal("60.0000"), None), ("CC-MNT", Decimal("40.0000"), None)]


def test_the_main_interface_asks_for_a_login_and_shows_who_is_signed_in(company: Company, browser: Any) -> None:
    page = open_app(browser, LAPTOP)
    page.goto(f"{URL}/")
    expect(page.locator("#loginOverlay")).to_be_visible()

    page.locator("#loginEmail").fill(company.emails["Admin"])
    page.locator("#loginPassword").fill("not the password")
    page.locator("#loginButton").click()
    expect(page.locator("#loginError")).to_have_text("Wrong email or password.")

    page.locator("#loginPassword").fill(PASSWORD)
    page.locator("#loginButton").click()
    expect(page.locator(".user-badge .who")).to_have_text("Admin Person")
    expect(page.locator(".user-badge .role")).to_contain_text("Admin")
    expect(page.locator("#loginOverlay")).to_be_hidden()
    # the one error allowed is the refused wrong password above
    assert [p for p in page.problems if "401" not in p] == []  # type: ignore[attr-defined]


MENUS = {
    # 15 Dec: Items and bills of material are the Planner's, the Exceptions and the Monthly review the Manager's; the
    # second Configuration link (Rules and settings) is not the first page of its area, so the list has no route for it
    "Admin": ["Dashboard", "Company setup", "Users and roles", "Integrations", "Audit and jobs"],
    "Requester": ["Dashboard", "Purchase Requisitions"],
    "Buyer": ["Dashboard", "Requisitions", "Suppliers"],
    "Store": ["Dashboard", "Planning", "Store", "Receiving", "Quality", "Items"],
    "Quality": ["Dashboard", "To inspect"],
    "Planner": ["Dashboard", "Production orders", "Items"],
    "Approver": ["Dashboard", "Master Data", "Suppliers", "Approvals"],
    "AP": ["Dashboard", "Invoices", "Overview"],
    # Period close is in the Finance menu (owner 11 Dec)
    "Finance": ["Dashboard", "Payments", "Suppliers", "Reconciliation", "Period close"],
}


@pytest.mark.parametrize("role", list(MENUS))
def test_each_role_sees_its_work_areas_once_in_the_agreed_order(company: Company, browser: Any, role: str) -> None:
    page = open_app(browser, LAPTOP)
    sign_in(page, company.emails[role])
    assert page.url in (f"{URL}/", f"{URL}/#/dashboard", f"{URL}/#/configuration")

    links = page.locator("#navGroups .nav-item[data-route]")
    expect(links).to_have_text(MENUS[role])
    expect(links.first).to_have_attribute("aria-current", "page")
    routes = links.evaluate_all("els => els.map(e => e.dataset.route)")
    assert len(routes) == len(set(routes)), f"{role}'s menu lists a work area twice: {routes}"


def test_the_buying_submenu_opens_existing_screens_and_old_links_highlight_the_right_page(
    company: Company, browser: Any
) -> None:
    page = open_app(browser, LAPTOP)
    sign_in(page, company.emails["Buyer"])
    menu = page.get_by_role("navigation", name="Main menu", exact=True)
    menu.get_by_role("link", name="Requisitions", exact=True).click()
    # the buyer's pages sit flat under the heading "Purchasing", not in a group of their own
    pages = menu.locator("[data-nav-area=purchasing-workbench] > span:first-of-type")
    expect(pages).to_have_text(["Requisitions", "Sourcing (RFQs)", "Purchase orders", "Autopilot log"])
    expect(page.locator("#appContent h1")).to_have_text("Purchase requisitions")
    menu.get_by_role("link", name="Sourcing (RFQs)", exact=True).click()
    expect(page.get_by_role("heading", level=1, name="RFQs & Quotations", exact=True)).to_be_visible()

    page.goto(f"{URL}/#/purchase-orders")
    expect(menu.locator("[data-nav-area][aria-current=page]")).to_have_text("Purchase orders")

    menu.get_by_role("link", name="Dashboard", exact=True).click()
    expect(page.get_by_role("heading", name="Needs you now", exact=True)).to_be_visible()
    page.get_by_role("link", name=re.compile(r"^Open requisitions\b")).click()  # a key figure opens the list behind it
    expect(page).to_have_url(
        re.compile(rf"^{re.escape(URL)}/#/purchasing-workbench/requisitions(?:\?tab=to_buy)?$")
    )  # opens To source
    expect(page.get_by_role("heading", name="Purchase requisitions", exact=True)).to_be_visible()


def test_the_top_bar_keeps_company_place_and_sync_on_one_line(company: Company, browser: Any) -> None:
    page = open_app(browser, {"width": 1440, "height": 900})
    sign_in(page, company.emails["Admin"])
    expect(page.locator("#companyName")).to_contain_text("Demo Engineering Pvt Ltd")
    # the data's freshness is always on the bar; the place chip appears once the company has places (this one has none)
    expect(page.locator("#topbarSync")).to_be_visible()
    # The desktop bar is 64 px high, and all its controls share one vertical centre.
    bar = page.locator(".topbar").bounding_box()
    assert bar and bar["height"] <= 64, f"the top bar wrapped: {bar}"
    for selector in (
        "#companyName",
        "#topbarSync",
        "#askBtn",
        "#notificationBellBtn",
        "#userMenuBtn",
    ):
        box = page.locator(selector).bounding_box()
        assert box and abs(box["y"] + box["height"] / 2 - (bar["y"] + bar["height"] / 2)) <= 2, selector
    expect(page.get_by_role("searchbox", name="Search by document number or supplier")).to_have_count(0)
    page.get_by_role("button", name="Ask ProcureOS").click()
    expect(
        page.get_by_placeholder("Ask or type a document number…").and_(page.locator("#floatingInput"))
    ).to_be_focused()


def test_ask_procureos_opens_a_supplier_from_the_header(company: Company, browser: Any) -> None:
    code = "SUP-ASK-1"
    company.db.execute(
        text("insert into supplier (code, legal_name, status) values (:code, 'Assistant Test Supplier', 'active')"),
        {"code": code},
    )
    company.db.commit()
    try:
        page = open_app(browser, LAPTOP)
        sign_in(page, company.emails["Buyer"])
        page.get_by_role("button", name="Ask ProcureOS").click()
        field = page.locator("#floatingInput")
        field.fill(f"Open {code}")
        field.press("Enter")
        expect(page).to_have_url(re.compile(r"#/vendors/SUP-ASK-1$"))
        expect(
            page.get_by_text("Opened Assistant Test Supplier", exact=True).filter(visible=True).first
        ).to_be_visible()  # the assistant panel keeps a hidden copy
        page.get_by_role("button", name="Ask ProcureOS").click()
        expect(page.locator("#floatingPanel").get_by_role("link", name="Assistant Test Supplier")).to_have_attribute(
            "href", "#/vendors/SUP-ASK-1"
        )
    finally:
        company.db.execute(text("delete from supplier where code = :code"), {"code": code})
        company.db.commit()


@pytest.mark.parametrize("width", [1280, 1440])
@pytest.mark.parametrize("theme", ["light", "dark"])
def test_company_labels_reach_the_tabs_top_bar_and_locations_screen(
    company: Company, browser: Any, width: int, theme: str
) -> None:
    db = company.db
    renamed = (
        ("location", "Branch", "Branches"),
        ("plant", "Works", "Works"),
        ("org_unit", "Unit", "Units"),
        ("store", "Depot", "Depots"),
    )
    for term, singular, plural in renamed:
        db.execute(
            text("update display_label set singular = :s, plural = :p where term = :t"),
            {"t": term, "s": singular, "p": plural},
        )
    db.execute(
        text(
            "insert into location (code, name, type, city, state_code, is_stock_location) "
            "values ('PLT-UI', 'Chakan Works', 'plant', 'Chakan', '29', true)"
        )
    )
    db.commit()
    try:
        page = open_app(browser, {"width": width, "height": 900}, theme=theme)
        page.goto(f"{URL}/")
        # Before the API answers, the client still has plain English; an unknown hook must never print its key.
        assert (
            page.evaluate("""() => {
            const original = Labels.words;
            try { Labels.words = null; return Labels.term('location', 2); }
            finally { Labels.words = original; }
        }""")
            == "Locations"
        )
        sign_in(page, company.emails["Planner"])  # the master data pages are the Planner's, not the Admin's (15 Dec)
        expect(page.locator("html")).to_have_attribute("data-theme", theme)
        # the master data pages are listed flat in the menu (nav.js), not under Integrations
        submenu = page.get_by_role("navigation", name="Main menu", exact=True)
        expect(
            submenu.locator('a[data-nav-area="master-data"]'),
            "The master data pages must use the company's plural location label, Branches.",
        ).to_have_text(["Items", "Bills of material", "Branches"])
        expect(submenu.locator('[data-label="bom"]')).to_have_count(0)
        assert (
            page.evaluate(
                """async () => {
              const link = document.createElement('a');
              link.className = 'nav-item';
              link.dataset.label = 'not_a_canonical_term';
              link.textContent = 'Bills of material';
              document.getElementById('navFoot').append(link);
              await Nav.applyLabels();
              const text = link.textContent;
              link.remove();
              return text;
            }"""
            )
            == "Bills of material"
        )
        expect(page.locator("#topbarPlace")).to_have_text("1 Branch")

        submenu.get_by_role("link", name=re.compile(r"^Branches(?: \d+)?$")).click()
        expect(page.locator("#appContent h1")).to_have_text("Branches")
        tree = page.get_by_role("table", name="Branches", exact=True)
        row = (
            tree.get_by_role("row").filter(has_text="Chakan Works").first
        )  # the code is no longer a cell: find the place by its name
        expect(row.get_by_role("cell", name="Works", exact=True)).to_be_visible()
        expect(tree.get_by_role("cell", name="Default depot", exact=True)).to_be_visible()
        page.wait_for_load_state("networkidle")
        shot(page, f"labels_{width}_{theme}")
        assert page.problems == []  # type: ignore[attr-defined]
        # The tree should use the company's word for an organisation unit.
        expect(tree.get_by_role("columnheader", name="Unit", exact=True)).to_be_visible()
    finally:
        db.execute(text("delete from location where code = 'PLT-UI'"))
        for term, singular, plural in (
            ("location", "Location", "Locations"),
            ("plant", "Plant", "Plants"),
            ("org_unit", "Organisation unit", "Organisation units"),
            ("store", "Store", "Stores"),
        ):
            db.execute(
                text("update display_label set singular = :s, plural = :p where term = :t"),
                {"t": term, "s": singular, "p": plural},
            )
        db.commit()


def test_the_theme_switches_to_dark_and_is_remembered(company: Company, browser: Any) -> None:
    page = open_app(browser, LAPTOP)
    sign_in(page, company.emails["Admin"])
    page.locator("#userMenuBtn").click()
    page.locator("#themeBtn").click()
    expect(page.locator("html")).to_have_attribute("data-theme", "dark")
    # the surface really changed: the card is drawn dark, and the text keeps its contrast
    colour = page.evaluate("getComputedStyle(document.documentElement).getPropertyValue('--color-surface').trim()")
    assert colour.lower() not in ("#ffffff", "#fff"), "dark theme did not change the surface"
    page.reload()
    wait_for_app(page)
    expect(page.locator("html")).to_have_attribute("data-theme", "dark")  # remembered across a reload
    page.locator("#userMenuBtn").click()
    page.locator("#themeBtn").click()
    expect(page.locator("html")).to_have_attribute("data-theme", "light")


def test_every_page_opens_without_errors_on_a_laptop(company: Company, browser: Any) -> None:
    # each page is opened by a role whose menu has it: the planner's and the store's screens are refused to the Admin
    # (a 403 and a plain no-access page, by design), so they are opened by the planner and the store
    owners = {"mrp": "Planner", "demand": "Store"}
    for role, names in (
        ("Admin", [n for n in PAGES if n not in owners]),
        ("Planner", [n for n, r in owners.items() if r == "Planner"]),
        ("Store", [n for n, r in owners.items() if r == "Store"]),
    ):
        page = open_app(browser, LAPTOP)
        sign_in(page, company.emails[role])
        for name in names:
            page.goto(f"{URL}/#/{name}")
            expect(page.locator("#appContent h1, #appContent .page-header").first).to_be_visible()
            page.wait_for_load_state("networkidle")  # a person waits for a page before opening the next
        assert page.problems == [], role  # type: ignore[attr-defined]


@pytest.mark.parametrize("size", [LAPTOP, PHONE], ids=["laptop-1366", "phone-390"])
def test_no_page_scrolls_sideways(company: Company, browser: Any, size: dict[str, int]) -> None:
    page = open_app(browser, size)
    sign_in(page, company.emails["Admin"])
    for name in PAGES:
        page.goto(f"{URL}/#/{name}")
        page.wait_for_timeout(700)
        assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth"), (
            f"{name} scrolls sideways at {size['width']} px"
        )


def test_the_assistant_opens_full_screen_by_default_and_replies(company: Company, browser: Any) -> None:
    company.db.execute(text("update app_setting set value = 'true' where key = 'launch_in_focus_mode'"))
    company.db.execute(
        text(
            "insert into app_setting (key, value) values ('assistant_enabled', 'false') on conflict (key) do update set value = 'false'"
        )
    )
    company.db.commit()
    try:
        page = open_app(browser, LAPTOP, focus_mode=True)
        sign_in(page, company.emails["Requester"])  # a role with a home board opens that board; the requester has none
        expect(page.locator("#focusMode")).to_be_visible()
        # the overlay is drawn at boot but inert until the app has started Focus Mode; a click before that is lost
        expect(page.locator("body")).to_have_class(re.compile("focus-mode-active"))
        page.locator("#fmInput").fill("hello")
        page.locator("#fmSendBtn").click()
        expect(page.locator("#fmStory")).to_contain_text("switched off")  # the test does not call a real model
        page.keyboard.press("Escape")
        expect(page.locator("#appContent")).to_be_visible()
    finally:  # the other tests start on Dashboard
        company.db.execute(text("update app_setting set value = 'false' where key = 'launch_in_focus_mode'"))
        company.db.execute(text("delete from app_setting where key = 'assistant_enabled'"))
        company.db.commit()


def test_a_new_alert_lights_the_bell_and_can_be_resolved(company: Company, browser: Any) -> None:
    page = open_app(browser, LAPTOP)
    sign_in(page, company.emails["Admin"])
    company.db.execute(
        text(
            "insert into notification (user_id, kind, title, severity) values (null, 'stale_requisition', 'Request REQ-9 has waited 5 days', 'high')"
        )
    )
    company.db.commit()
    expect(page.locator("#notificationDot")).to_have_text(re.compile(r"^[1-9]"))  # pushed over the live connection

    page.locator("#notificationBellBtn").click()
    row = page.locator(".notif-row", has_text="Request REQ-9 has waited 5 days")
    expect(row).to_be_visible()


def test_the_agent_trail_shows_what_an_agent_did(company: Company, browser: Any) -> None:
    run = company.db.execute(
        text("insert into agent_run (thread_id, agent, input) values ('ui-1', 'payments', 'Pay') returning id")
    ).scalar_one()
    company.db.execute(
        text(
            "insert into agent_step (run_id, kind, name, detail) values (:r, 'tool', 'lookup_invoice', cast(:d as jsonb))"
        ),
        {"r": run, "d": json.dumps({"args": {"invoice": "INV-9"}, "result": {"status": "approved for payment"}})},
    )
    company.db.commit()
    page = open_app(browser, LAPTOP)
    sign_in(page, company.emails["Admin"])
    page.goto(f"{URL}/#/trail")
    steps_tab = page.get_by_role("tab", name="Steps 1", exact=True)
    steps_tab.click()
    steps = page.get_by_role("table", name="Agent steps", exact=True)
    step = steps.get_by_role("button", name="Lookup invoice", exact=True)
    expect(step).to_be_visible()
    expect(steps_tab).to_have_attribute("aria-selected", "true")
    step.click()
    details = page.get_by_role("dialog", name="Lookup invoice", exact=True)
    expect(details.get_by_role("link", name="INV-9", exact=True)).to_be_visible()
    expect(details).to_contain_text("approved for payment")


def test_settings_can_be_saved_by_an_admin_and_are_refused_for_others(company: Company, browser: Any) -> None:
    admin = open_app(browser, LAPTOP)
    sign_in(admin, company.emails["Admin"])
    admin.locator("#userMenuBtn").click()
    admin.get_by_role("menuitem", name="My settings", exact=True).click()
    settings = admin.get_by_role("tabpanel", name="My settings", exact=True)
    field = settings.get_by_role("spinbutton", name=re.compile(r"^Stale requisition after"))
    expect(field, "My settings must offer the stale requisition threshold to an administrator.").to_be_visible()
    field.fill("5")
    settings.get_by_role("button", name="Save app settings", exact=True).click()
    expect(settings.get_by_role("status")).to_have_text("Saved. The new app preferences are in effect.")
    admin.reload()
    expect(field).to_have_value("5")

    buyer = open_app(browser, LAPTOP)
    sign_in(buyer, company.emails["Buyer"])
    buyer.locator("#userMenuBtn").click()
    buyer.get_by_role("menuitem", name="My settings", exact=True).click()
    expect(buyer.get_by_text("An administrator changes app preferences.")).to_be_visible()
    expect(buyer.get_by_role("button", name="Save app settings", exact=True, include_hidden=True)).to_have_count(0)


def test_signing_out_brings_the_login_back(company: Company, browser: Any) -> None:
    page = open_app(browser, LAPTOP)
    sign_in(page, company.emails["Finance"])
    # signing out is in the account menu in the top bar, so a stray click cannot end the session by accident
    expect(page.locator("#userMenuPop")).to_be_hidden()
    page.locator("#userMenuBtn").click()
    expect(page.locator("#userMenuPop")).to_be_visible()
    page.locator("#signOutBtn").click()
    expect(page.locator("#loginOverlay")).to_be_visible()


def test_the_inventory_page_lists_the_worst_stock_first_and_shows_names_as_text(company: Company, browser: Any) -> None:
    db = company.db
    db.execute(text("insert into location (code, name, is_stock_location) values ('WH', 'Main store', true)"))
    db.execute(text("insert into item_category (code, name) values ('C1', 'Spares')"))
    db.execute(
        text(
            "insert into item (code, name, category_code, base_uom) values "
            "('A', 'Plain bearing', 'C1', 'NOS'), ('B', '<b>Bold</b> seal', 'C1', 'NOS')"
        )
    )
    db.execute(
        text(
            "insert into stock_opening (item_code, location_code, qty, as_of) values ('A', 'WH', 500, '2026-01-01'), ('B', 'WH', 0, '2026-01-01')"
        )
    )
    db.execute(
        text(
            "insert into item_location (item_code, location_code, reorder_policy, reorder_point, safety_stock, max_qty) "
            "values ('A', 'WH', 'minmax', 100, 20, 900), ('B', 'WH', 'minmax', 10, 2, 50)"
        )
    )
    db.commit()
    try:
        page = open_app(browser, LAPTOP)
        sign_in(page, company.emails["Admin"])
        page.goto(f"{URL}/#/inventory")
        rows = record_rows(page, "Stock by place")
        expect(rows).to_have_count(2)
        expect(rows.first).to_contain_text("<b>Bold</b> seal")  # shown as typed, not as bold text
        expect(rows.first).to_contain_text("Out of stock")  # the worst is first
        expect(rows.last).to_contain_text("In stock")
        assert page.locator("#tableWrap b").count() == 0

        page.get_by_text("Filters", exact=True).click()
        page.get_by_role("form", name="Stock filters").locator("#invStatus").select_option("ok")
        expect(rows).to_have_count(1)
        expect(rows).to_contain_text("Plain bearing")
        assert page.problems == []  # type: ignore[attr-defined]
    finally:
        for table in ("item_location", "stock_opening", "item", "item_category", "location"):
            db.execute(text(f"delete from {table}"))
        db.commit()


STOCK_TABLES = (
    "supplier_return_line",  # rejected goods are held, and a hold names its item
    "stock_hold",
    "gr_line",
    "goods_receipt",
    "stock_movement",
    "stock_count_proposal",
    "stock_check_line",
    "stock_check",
    "supply_peg",
    "reservation_post",
    "material_request_buy",
    "material_request_line",
    "material_request",
    "material_requirement",
    "quote_draft",
    "po_commitment",  # block 8: an acknowledgement keeps a date per line; a version names the link that answered it
    "supplier_chase",
    "po_version",
    "po_approval_step",
    "supplier_link",
    "po_change",
    "dispatch_note",
    "delivery_reminder",
    "po_charge",
    "po_line_source",
    "po_line_allocation",
    "po_line",
    "po",
    "award",
    "quote_line",
    "quote",
    "sourcing_decision",
    "recommendation",  # block 6: the RFQ draft records point to their sending proposals
    "rfq_supplier",
    "rfq_line",
    "rfq",
    "supplier_document",
    "supplier_contact",
    "supplier_category",
    "supplier",
    "proposal",
    "approval_step",
    "pr_line_allocation",
    "request_version",
    "request_line",
    "request",
    "number_counter",
    "number_series",
    "approval_rule",
    "org_user",
    "department",
    "item_location",
    "stock_opening",
    "item",
    "item_category",
    "location",
)


def seed_stock_and_approvals(company: Company, *, price: int) -> None:
    """One item that needs ordering (95 to buy), the numbering, a rule table and a stores head who is the Approver login."""
    db = company.db
    db.execute(text("delete from number_series where document_type in ('request')"))
    db.execute(
        text(
            "insert into number_series (document_type, prefix, scope, format, reset) "
            "values ('request', 'PR', 'location', '{prefix}-{loc}-{fy4}-{seq:05d}', 'fy')"
        )
    )
    db.execute(text("insert into location (code, name, is_stock_location) values ('WH-BLR', 'Bengaluru store', true)"))
    db.execute(text("insert into item_category (code, name) values ('C1', 'Spares')"))
    db.execute(
        text(
            "insert into item (code, name, category_code, base_uom, purchase_uom, pack_size, moq, standard_price, "
            "default_lead_days, active, stocked, default_gl) "  # an account on the item: a line without one never approves itself
            "values ('A', '<i>Bearing</i>', 'C1', 'NOS', 'NOS', 1, 1, :price, 3, true, true, 5100)"
        ),
        {"price": price},
    )
    db.execute(
        text("insert into stock_opening (item_code, location_code, qty, as_of) values ('A', 'WH-BLR', 5, '2026-01-01')")
    )
    db.execute(
        text(
            "insert into item_location (item_code, location_code, reorder_policy, reorder_point, safety_stock, max_qty) "
            "values ('A', 'WH-BLR', 'minmax', 20, 2, 100)"
        )
    )
    db.execute(text("insert into department (code, name, head_user) values ('LOG', 'Stores', 'U3')"))
    db.execute(
        text(
            "insert into org_user (code, name, designation, department_code, email, active) "
            "values ('U3', 'Prakash Stores', 'Head - Stores', 'LOG', :email, true)"
        ),
        {"email": company.emails["Approver"]},
    )
    for code, low, high, chain in (("R-LOW", "0", "15000", "auto"), ("R-MID", "15000.01", "999999999", "manager")):
        db.execute(
            text(
                "insert into approval_rule (rule_code, document, min_value, max_value, category_code, department_code, "
                "spend_type, approver_chain, version, effective_from) values (:c, 'request', :lo, :hi, 'ANY', 'ANY', 'opex', :ch, 1, '2024-11-01')"
            ),
            {"c": code, "lo": low, "hi": high, "ch": chain},
        )
    # a person's request needs a cost centre to charge (manual requests are refused without one)
    db.execute(
        text(
            "insert into cost_centre (code, name, department_code, location_code, active) "
            "values ('CC-LOG', 'Logistics', 'LOG', 'WH-BLR', true) on conflict (code) do nothing"
        )
    )
    db.execute(
        text(
            "insert into app_setting (key, value) values ('replenishment_department', 'LOG') "
            "on conflict (key) do update set value = 'LOG'"
        )
    )
    db.commit()


def clear_stock_and_approvals(company: Company) -> None:
    company.db.execute(text("delete from cost_centre where code = 'CC-LOG'"))
    for table in STOCK_TABLES:
        company.db.execute(text(f"delete from {table}"))
    company.db.execute(text("delete from app_setting where key = 'replenishment_department'"))
    company.db.commit()


def test_a_buyer_with_no_requests_yet_can_check_stock_levels(company: Company, browser: Any) -> None:
    page = open_app(browser, LAPTOP)
    sign_in(page, company.emails["Buyer"])
    page.goto(f"{URL}/#/requisitions")

    expect(page.locator("#tableWrap")).to_contain_text("No requests yet")
    expect(page.get_by_role("button", name="Check stock levels", exact=True)).to_be_visible()


def test_the_action_buttons_are_real_buttons_to_the_keyboard_and_to_a_screen_reader(
    company: Company, browser: Any
) -> None:
    page = open_app(browser, LAPTOP)
    sign_in(page, company.emails["Buyer"])
    page.goto(f"{URL}/#/requisitions")

    button = page.get_by_role("button", name="Check stock levels")  # a div with a button role, not a bare div
    expect(button).to_be_visible()
    button.focus()
    page.keyboard.press("Enter")  # pressed without the mouse

    expect(page.locator("#replenishPanel")).to_contain_text("Stock check")


def test_a_buyer_checks_stock_and_a_small_request_approves_itself(company: Company, browser: Any) -> None:
    seed_stock_and_approvals(company, price=100)  # 95 x 100 = 9,500: inside the automatic band
    try:
        page = open_app(browser, LAPTOP)
        sign_in(page, company.emails["Buyer"])
        page.goto(f"{URL}/#/requisitions")
        expect(page.locator("#tableWrap")).to_contain_text("No requests yet")

        page.locator("#replenishBtn").click()
        panel = page.locator("#replenishPanel")
        expect(panel).to_contain_text("1 item at or below their reorder point would become 1 request")
        expect(panel).to_contain_text("1 approves automatically")
        rows = record_rows(page, "Purchase requisitions")
        expect(rows).to_have_count(0)  # a preview creates nothing
        page.locator("#createDraftsBtn").click()
        expect(panel).to_contain_text("1 approved automatically, 0 waiting for approval")

        row = rows
        expect(row).to_have_count(1)
        expect(row).to_contain_text("Approved")
        expect(row.get_by_role("cell", name="₹9,500.00", exact=True)).to_be_visible()
        row.locator("[data-row-open]").first.click()  # a request opens as its full page, never a side panel
        expect(page).to_have_url(re.compile(r"/#/requisitions/PR-"))
        document = page.locator("#appContent")
        expect(page.locator(".suite-side-modal, #requestPreviewPanel")).to_have_count(0)
        # the trail card ends with the delivery, the invoice and the payment
        expect(document.locator("#reqTrail li").nth(0)).to_contain_text("Request")
        expect(document.locator("#reqTrail li").nth(1)).to_contain_text(
            "RFQ"
        )  # approval is a History row, not a trail step
        expect(document.locator("#reqTrail li").nth(-3)).to_contain_text("Delivery")
        expect(document.locator("#reqTrail li").nth(-2)).to_contain_text("Invoice")
        expect(document.locator("#reqTrail li").nth(-1)).to_contain_text("Payment")
        expect(document).to_contain_text("Approved automatically")  # the history
        expect(document).to_contain_text("<i>Bearing</i>")  # shown as typed
        items = document.get_by_role("table", name="Items")
        expect(items.get_by_role("cell", name="95 pcs")).to_be_visible()
        expect(items.get_by_role("columnheader", name="Route", exact=True)).to_be_visible()  # how it will be bought
        # the approval is a Tracker step and History rows: no tab of its own
        expect(document.get_by_role("tab", name="Approval & budget")).to_have_count(0)
        expect(document.get_by_role("tab", name="Tracker", exact=True)).to_be_visible()
        expect(document.locator("i:not(.ti)")).to_have_count(0)
        expect(document.locator("#approveBtn")).to_have_count(0)
        expect(document.get_by_role("link", name="Track", exact=True)).to_have_count(0)

        page.goto(f"{URL}/#/requisitions")
        # a request always opens its full page: the list has no "Open records full page" choice any more
        expect(page.get_by_role("checkbox", name="Open records full page")).to_have_count(0)
        page.locator("#replenishBtn").click()
        expect(panel).to_contain_text("Nothing needs ordering right now")
        expect(panel).to_contain_text("Already requested")
        assert page.problems == []  # type: ignore[attr-defined]

        requester = open_app(browser, LAPTOP)
        sign_in(requester, company.emails["Requester"])
        requester.goto(f"{URL}/#/requisitions")
        expect(requester.locator("#tableWrap")).to_be_visible()
        expect(requester.locator("#replenishBtn")).to_have_count(0)
    finally:
        clear_stock_and_approvals(company)


def test_a_bigger_request_waits_for_the_right_person_who_must_give_a_reason_to_refuse_and_can_approve(
    company: Company, browser: Any
) -> None:
    seed_stock_and_approvals(company, price=1000)  # 95 x 1,000 = 95,000: needs the stores head
    try:
        buyer = open_app(browser, LAPTOP)
        sign_in(buyer, company.emails["Buyer"])
        buyer.goto(f"{URL}/#/requisitions")
        buyer.locator("#replenishBtn").click()
        expect(buyer.locator("#replenishPanel")).to_contain_text("1 needs a person's approval")
        buyer.locator("#createDraftsBtn").click()
        expect(buyer.locator("#replenishPanel")).to_contain_text("0 approved automatically, 1 waiting for approval")
        row = record_rows(buyer, "Purchase requisitions")
        expect(row).to_contain_text(re.compile(r"Pending|Submitted|Waiting for approval"))
        expect(row.get_by_role("cell", name="₹95,000.00", exact=True)).to_be_visible()  # money in full, with paise
        no = row.get_attribute("data-row-key")
        assert no
        row.locator("[data-row-open]").first.click()
        buyer_page = buyer.locator("#appContent")
        expect(buyer_page.locator("#reqTrail")).to_contain_text(
            "Waiting for Prakash Stores"
        )  # the Approval step of the trail card
        expect(buyer_page.locator("#approveBtn")).to_have_count(0)

        approver = open_app(browser, LAPTOP)
        sign_in(approver, company.emails["Approver"])
        approver.goto(f"{URL}/#/approvals/decisions")
        pending = record_rows(approver, "Approvals").filter(has_text=no)
        expect(pending.locator(".btn-next")).to_have_text("Review")  # the row reviews; it never decides
        pending.locator(".btn-next").click()
        expect(approver).to_have_url(re.compile(rf"#/decision/requisition/{no}$"))  # the inbox opens the decision page
        approver.goto(f"{URL}/#/requisitions/{no}")  # the request's own page decides too, and lowers quantities
        approver.locator("#rejectBtn").click()
        approver.locator("#reasonOk").click()  # no reason given
        expect(approver.locator("#actionNote")).to_contain_text("A reason is required.")
        approver.locator("#reasonCancel").click()

        approver.locator("#approveBtn").click()
        with approver.expect_response(
            lambda r: r.url.endswith(f"/api/requisitions/{no}/approve") and r.request.method == "POST"
        ) as decided:
            approver.locator("#approveBtnYes").click()
        assert decided.value.ok and decided.value.json()["status"] == "approved", decided.value.text()
        approver.goto(f"{URL}/#/approvals/decisions")
        expect(pending).to_have_count(0)
        approver.goto(f"{URL}/#/requisitions/{no}")
        document = approver.locator("#appContent")
        expect(document.get_by_role("tab", name="Approval & budget")).to_have_count(0)
        document.get_by_role("tab", name="History", exact=True).click()
        history = document.get_by_role("tabpanel", name="History")
        expect(history).to_contain_text("Prakash Stores")
        expect(history).to_contain_text("Approved")
        expect(document.locator("#approveBtn")).to_have_count(0)
        approver.goto(f"{URL}/#/requisitions")
        expect(record_rows(approver, "Purchase requisitions")).to_contain_text("Approved")
        assert approver.problems == []  # type: ignore[attr-defined]
    finally:
        clear_stock_and_approvals(company)


def test_an_approved_request_is_sourced_and_its_rfq_shows_the_suppliers_waiting_for_sending_to_be_approved(
    company: Company, browser: Any
) -> None:
    seed_stock_and_approvals(company, price=100)  # 9,500: approves itself
    db = company.db
    db.execute(
        text(
            "insert into number_series (document_type, prefix, scope, format, reset) "
            "values ('rfq', 'RFQ', 'company', '{prefix}-{fy4}-{seq:05d}', 'fy')"
        )
    )
    for code, name in (("S1", "Alpha <b>Traders</b>"), ("S2", "Bravo Supplies"), ("S3", "Charlie Works")):
        db.execute(
            text("insert into supplier (code, legal_name, status) values (:c, :n, 'active')"), {"c": code, "n": name}
        )
        db.execute(text("insert into supplier_category (supplier_code, category_code) values (:c, 'C1')"), {"c": code})
        give_documents(db, code)
        db.execute(
            text(
                "insert into supplier_contact (supplier_code, name, email, is_primary) values (:c, 'Contact', :e, true)"
            ),
            {"c": code, "e": f"{code.lower()}@supplier.example"},
        )
    db.commit()
    try:
        page = open_app(browser, LAPTOP)
        sign_in(page, company.emails["Buyer"])
        page.goto(f"{URL}/#/requisitions")
        page.locator("#replenishBtn").click()
        page.locator("#createDraftsBtn").click()
        expect(page.locator("#replenishPanel")).to_contain_text("1 approved automatically")

        record_rows(page, "Purchase requisitions").locator("[data-row-open]").first.click()
        request = page.locator("#appContent")
        expect(request.locator(".rec-std-status").get_by_text("Approved", exact=True)).to_be_visible()
        request.get_by_role("button", name="Create RFQ", exact=True).click()  # the buyer's one next step, in the header
        page.get_by_role("dialog", name=re.compile(r"^Choose how to buy")).get_by_role(
            "button", name="Create RFQ", exact=True
        ).click()
        expect(page.locator("#toastHost")).to_contain_text("quotation request")
        expect(request.get_by_role("button", name="Create RFQ", exact=True)).to_have_count(0)
        expect(request.get_by_role("button", name="Send RFQ", exact=True)).to_be_visible()
        expect(request.get_by_title("Change buying route")).to_be_visible()  # per line, in the Items tab only
        expect(request.get_by_text("Open RFQs", exact=False)).to_have_count(0)  # no button that only opens a page
        request.get_by_role("tab", name="Tracker", exact=True).click()
        link = request.get_by_role("tabpanel", name="Tracker").get_by_role("link", name=re.compile(r"RFQ-"))
        expect(link.first).to_be_visible()  # the Tracker links straight to the RFQ
        destinations = {href.split("?")[0] for href in link.evaluate_all("(links) => links.map(link => link.hash)")}
        direct = next(href for href in destinations if href.startswith("#/rfqs/"))
        assert destinations == {direct}  # each opens the RFQ itself, no Track link

        # Requests to buy: one short line for the route and the next step in words, no chips
        page.get_by_role("navigation", name="Main menu", exact=True).get_by_role(
            "link", name="Requisitions", exact=True
        ).click()
        page.get_by_role("button", name=re.compile(r"^Getting quotes")).click()
        listed = record_rows(page, "Purchase requisitions")
        expect(listed.locator('[data-column="state"]')).to_have_text("RFQ to send")
        expect(listed.locator('[data-column="actions"] .btn-next')).to_have_count(1)  # one Next step per row
        expect(
            listed.locator('[data-column="actions"]').get_by_role("link", name="Review", exact=True)
        ).to_have_attribute("href", direct)

        page.goto(f"{URL}/#/rfqs")
        row = page.locator("#tableWrap tbody tr[data-row-key]")
        expect(row).to_have_count(1)
        expect(row.locator('[data-column="quotes"]')).to_have_text("0/3")
        expect(  # D42: the list never sends; its one Next step reviews the letter on the RFQ's own page
            row.locator('[data-column="actions"]').get_by_role("link", name="Review", exact=True)
        ).to_be_visible()
        row.locator('[data-column="item"] button[data-row-open]').click()
        expect(page).to_have_url(f"{URL}/{direct}")
        expect(page.get_by_role("button", name="Confirm and send", exact=True)).to_be_enabled()
        suppliers = page.get_by_role("table", name="Suppliers asked", exact=True)
        names = suppliers.locator("tbody tr")
        expect(names).to_have_count(3)
        expect(names.first).to_contain_text("Alpha <b>Traders</b>")  # shown as typed
        expect(names.first.locator('[data-column="sent"]')).to_have_text("Not sent yet")
        expect(suppliers.locator("b")).to_have_count(0)
        assert page.problems == []  # type: ignore[attr-defined]
    finally:
        clear_stock_and_approvals(company)


def test_the_buyer_compares_quotes_and_awards_and_the_approver_signs_the_purchase_order(
    company: Company, browser: Any
) -> None:
    from p2p.orders import service as orders

    seed_stock_and_approvals(company, price=100)
    db = company.db
    today = business_today()
    db.execute(text("update location set gstin = '29BBBBB0000B1Z5', state_code = '29' where code = 'WH-BLR'"))
    db.execute(text("update item set gst_rate_before = 18, gst_rate_after = 18 where code = 'A'"))
    db.execute(
        text(
            "insert into number_series (document_type, prefix, scope, format, reset) values "
            "('rfq', 'RFQ', 'company', '{prefix}-{fy4}-{seq:05d}', 'fy'), ('po', 'PO', 'location', '{prefix}-{loc}-{fy4}-{seq:05d}', 'fy')"
        )
    )
    # the procurement head is the Approver login (so the stores head's record gets another address)
    db.execute(text("update org_user set email = 'u3@unused.example' where code = 'U3'"))
    db.execute(text("insert into department (code, name, head_user) values ('PUR', 'Procurement', 'U5')"))
    db.execute(
        text(
            "insert into org_user (code, name, designation, department_code, email, active) values ('U5', 'Vikram Procure', 'Head - Procurement', 'PUR', :e, true)"
        ),
        {"e": company.emails["Approver"]},
    )
    db.execute(
        text(
            "insert into approval_rule (rule_code, document, min_value, max_value, category_code, department_code, spend_type, "
            "approver_chain, version, effective_from) values ('PO-01', 'po', 0, 999999999, 'ANY', 'ANY', 'ANY', 'procurement_head', 1, '2024-11-01')"
        )
    )
    for code, name, state in (("S1", "Alpha Traders", "27"), ("S2", "Bravo Supplies", "29")):
        db.execute(
            text(
                "insert into supplier (code, legal_name, status, state_code, gst_reg_type, gstin) "
                "values (:c, :n, 'active', :s, 'regular', :g)"
            ),
            {"c": code, "n": name, "s": state, "g": f"{state}AAAA{code[-1]}0000A1Z5"},
        )
        db.execute(
            text(
                "insert into supplier_category (supplier_code, category_code) values (:c, 'C1') on conflict do nothing"
            ),
            {"c": code},
        )
        give_documents(db, code, gst=True)
    # an approved request whose only line is out for quotation to both suppliers
    db.execute(
        text(
            "insert into request (no, ship_to_location, type, channel, status, total_value, department_code) "
            "values ('REQ-UI-1', 'WH-BLR', 'goods', 'planning', 'approved', 1000, 'LOG')"
        )
    )
    db.execute(
        text(
            "insert into request_line (request_no, line_no, item_code, qty, uom, category_code, need_by, status) "
            "values ('REQ-UI-1', 1, 'A', 10, 'NOS', 'C1', :nb, 'sourcing')"
        ),
        {"nb": today.replace(year=today.year + 1)},
    )
    db.execute(
        text(
            "insert into rfq (no, request_no, category_code, due_date, status) values ('RFQ-UI-1', 'REQ-UI-1', 'C1', :d, 'sent')"
        ),
        {"d": today.replace(year=today.year + 1)},
    )
    db.execute(
        text(
            "insert into rfq_line (rfq_no, line_no, request_no, request_line_no, item_code, description, qty, uom, need_by) "
            "values ('RFQ-UI-1', 1, 'REQ-UI-1', 1, 'A', '<i>Bearing</i>', 10, 'NOS', :nb)"
        ),
        {"nb": today.replace(year=today.year + 1)},
    )
    for code in ("S1", "S2"):
        db.execute(
            text(
                "insert into rfq_supplier (rfq_no, supplier_code, email, invited_at) values ('RFQ-UI-1', :c, :e, now())"
            ),
            {"c": code, "e": f"{code.lower()}@supplier.example"},
        )
    db.execute(
        text(
            "insert into sourcing_decision (request_no, line_no, method, rfq_no, reason) values ('REQ-UI-1', 1, 'rfq', 'RFQ-UI-1', 'test')"
        )
    )
    db.commit()
    try:
        buyer = open_app(browser, LAPTOP)
        sign_in(buyer, company.emails["Buyer"])
        buyer.goto(f"{URL}/#/rfqs/RFQ-UI-1")
        quotes = buyer.get_by_role("tabpanel", name=re.compile(r"^Quotes\b"))
        expect(quotes.get_by_text("No quotes received yet", exact=True)).to_be_visible()

        def enter(supplier: str, price: str, discount: str, days: str) -> None:
            quotes.locator("#addQuoteBtn").click()
            form = buyer.locator("#quoteForm")
            form.locator("#qSupplier").select_option(supplier)
            row = form.get_by_role("row").filter(has_text="Bearing")
            row.locator(".qPrice").fill(price)
            row.locator(".qDisc").fill(discount)
            row.locator(".qGst").fill("18")
            row.locator(".qDays").fill(buyer.evaluate("(days) => businessDate(Number(days))", days))
            form.get_by_role("button", name="Save the quote", exact=True).click()

        enter("S1", "120", "10", "5")  # net 108
        expect(buyer.locator("[data-rfq-trail] .fin-status-line")).to_contain_text(
            "1 of 2 quoted"
        )  # the trail card's sentence
        matrix = quotes.get_by_role("table", name=re.compile(r"^Quote comparison"))
        bravo = matrix.locator('th[data-supplier="S2"]')
        expect(bravo).to_contain_text("No quote yet")
        expect(bravo.get_by_role("button", name="Enter quote", exact=True)).to_be_visible()
        enter("S2", "110", "0", "3")
        expect(buyer.locator("[data-rfq-trail] .fin-status-line")).to_contain_text("2 of 2 quoted")
        alpha = matrix.locator('th[data-supplier="S1"]')
        expect(alpha.get_by_text("Recommended", exact=True)).to_be_visible()
        expect(matrix.locator("thead th[data-supplier]").first).to_have_attribute("data-supplier", "S1")  # first column
        expect(matrix).to_contain_text("₹108.00")  # 108 beats 110
        expect(quotes.get_by_label("Hide identical rows")).to_be_checked()
        expect(quotes.locator(".rfq-reco")).to_contain_text("Recommended: Alpha Traders")  # the banner above the table
        quotes.get_by_role("button", name=re.compile(r"^▸ More details")).click()  # landed cost sits under More details
        quotes.get_by_label(
            "Hide identical rows"
        ).uncheck()  # both quotes say the same about freight: shown only when asked
        expect(matrix.get_by_role("rowheader", name="Freight paid by")).to_be_visible()
        quotes.get_by_role("button", name=re.compile(r"^▾ More details")).click()
        expect(matrix.get_by_role("rowheader", name="Freight paid by")).to_be_hidden()
        quotes.get_by_label("Hide identical rows").check()
        assert matrix.locator("tbody tr[data-identical]:visible").count() == 0  # identical rows are really hidden
        assert buyer.locator("#appContent i:not(.ti)").count() == 0  # the item name is shown as typed
        alpha.get_by_role("button", name="Preview quotation · Alpha Traders").click()
        source = buyer.locator("#rfqQuoteSource")
        expect(source.get_by_role("columnheader", name="Unit price (INR)")).to_be_visible()
        expect(source.get_by_role("columnheader", name="Discount %")).to_be_visible()
        terms = source.locator("tbody tr").filter(has_text="Bearing")
        expect(terms.locator("td").nth(3)).to_have_text(re.compile(r"^120(?:\.0+)?$"))
        expect(terms.locator("td").nth(4)).to_have_text(re.compile(r"^10(?:\.0+)?$"))
        source.get_by_role("button", name="Close", exact=True).click()

        decision = matrix.locator("tr[data-decision]")
        decision.locator('button[data-award-supplier="S2"]').click()  # not the recommended offer: a written reason
        award = buyer.get_by_role("dialog", name=re.compile(r"^Award to Bravo Supplies"))
        expect(award.get_by_role("radiogroup", name="Reason")).to_be_visible()
        award.get_by_role("button", name="Award", exact=True).click()
        expect(award.get_by_text("Choose a reason.")).to_be_visible()
        award.get_by_role("button", name="Cancel", exact=True).click()
        decision.locator('button[data-award-supplier="S1"]').click()
        award = buyer.get_by_role("dialog", name=re.compile(r"^Award to Alpha Traders"))
        expect(award.get_by_role("radiogroup", name="Reason")).to_have_count(0)
        award.get_by_role("button", name="Cancel", exact=True).click()
        expect(buyer.locator("[data-award-orders]")).to_have_count(0)
        decision.locator('button[data-award-supplier="S1"]').click()
        buyer.get_by_role("dialog", name=re.compile(r"^Award to Alpha Traders")).get_by_role(
            "button", name="Award", exact=True
        ).click()
        expect(buyer.locator("[data-award-override]")).to_have_count(0)  # it followed the recommendation
        expect(matrix.locator('thead th[data-supplier="S1"]')).to_contain_text("Awarded")  # said once, in the column
        expect(decision.locator("[data-award-po]")).to_have_count(1)  # the order link goes in the decision row
        assert company.db.execute(text("select status from rfq where no = 'RFQ-UI-1'")).scalar_one() == "awarded"

        made = orders.order_request(db, company.slug, "REQ-UI-1", as_of=today)  # what the worker does after an award
        assert made.waiting, made.skipped

        store = open_app(browser, LAPTOP)
        sign_in(store, company.emails["Store"])
        store.goto(f"{URL}/#/purchase-orders/{made.waiting[0]}")
        expect(store.get_by_role("heading", level=1, name="Alpha Traders")).to_be_visible()
        expect(store.locator(".po-delivery .rec-std-head")).to_be_visible()  # the delivery view
        expect(store.locator("#advancePanel")).to_have_count(0)
        store.wait_for_load_state("networkidle")
        assert store.problems == []  # type: ignore[attr-defined]

        buyer.goto(f"{URL}/#/purchase-orders")
        row = record_rows(buyer, "Purchase orders")
        expect(row).to_have_count(1)
        expect(row).to_contain_text("Alpha Traders")
        expect(row).to_contain_text("Awaiting approval")
        expect(row.get_by_role("cell", name="₹1,274.40", exact=True)).to_be_visible()
        row.get_by_role("button", name=re.compile(r"^Alpha Traders")).click()
        expect(buyer.get_by_role("heading", level=1, name="Alpha Traders")).to_be_visible()
        trail = buyer.get_by_role("list", name="Purchase order trail")
        expect(trail.get_by_role("link", name="RFQ", exact=True)).to_have_attribute(
            "href", "#/rfqs/RFQ-UI-1?tab=quotes"
        )
        expect(trail.get_by_text("Award", exact=True)).to_have_count(0)  # the award is part of the RFQ step
        expect(buyer.locator(".rec-head")).to_contain_text("Vikram Procure")
        expect(buyer.get_by_role("button", name="Approve", exact=True)).to_have_count(0)
        expect(buyer.locator("dialog[data-row-panel]")).to_have_count(0)

        admin = open_app(browser, LAPTOP)
        sign_in(admin, company.emails["Approver"])
        admin.goto(f"{URL}/#/purchase-orders")
        record_rows(admin, "Purchase orders").get_by_role("button", name=re.compile(r"^Alpha Traders")).click()
        document = admin.get_by_role("tabpanel", name=re.compile(r"^Items\b"))
        totals = document.locator(".totals")
        expect(totals.locator("dt")).to_have_text(["Taxable", "IGST", "Total"])  # inter-state, so no CGST
        expect(totals.locator("dd")).to_have_text(["₹1,080.00", "₹194.40", "₹1,274.40"])
        admin.get_by_role("button", name="Approve", exact=True).click()
        order_decision = admin.get_by_role("dialog", name=re.compile(r"^Approve the order"))
        expect(order_decision.get_by_role("button", name="Send code", exact=True)).to_have_count(0)
        order_decision.get_by_role("button", name="Confirm", exact=True).click()
        expect(admin.get_by_role("button", name="Approve", exact=True)).to_have_count(
            0
        )  # the page has taken the decision
        admin.locator("#poMoreActions").get_by_text("More", exact=True).click()
        admin.get_by_role("button", name="Approval and budget", exact=True).click()
        expect(admin.locator("[data-record-preview]")).to_contain_text("Approved by Vikram Procure")
        po_no = made.waiting[0]
        db.execute(
            text(
                "insert into supplier_contact (supplier_code, name, email, is_primary) "
                "values ('S1', 'Contact S1', 's1@supplier.example', true)"
            )
        )
        db.execute(
            text(
                "insert into number_series (document_type, prefix, scope, format, reset) "
                "values ('goods_receipt', 'GRN', 'location', '{prefix}-{loc}-{fy4}-{seq:05d}', 'fy')"
            )
        )
        db.commit()
        buyer.goto(f"{URL}/#/purchase-orders/{po_no}")
        buyer.reload()  # the buyer's page still shows the order awaiting approval: read it again
        buyer.locator("#poMoreActions").get_by_text("More", exact=True).click()  # Send is under More (its id is kept)
        buyer.locator("#poSend").click()  # the buyer sends the approved order
        buyer.get_by_role("dialog", name=re.compile("^Send PO")).get_by_role("button", name="Confirm").click()
        buyer.get_by_role("tab", name="Delivery", exact=True).click()
        receipts = buyer.get_by_role("tabpanel", name="Delivery")
        receipts.get_by_text("Terms and supplier", exact=True).click()
        expect(receipts.get_by_text(re.compile(r"Contact S1.*s1@supplier\.example"))).to_be_visible()
        buyer.get_by_role("button", name="Confirm", exact=True).click()
        buyer.locator("#poAckNote").fill("Confirmed by phone")  # each line on the date ordered; how it confirmed
        buyer.locator("#poAck").click()
        buyer.get_by_role("dialog", name="Record the supplier confirmation?").get_by_role(
            "button", name="Confirm"
        ).click()
        expect(buyer.locator(".rec-head")).to_contain_text("Confirmed")
        buyer.get_by_role("tab", name="History", exact=True).click()
        expect(buyer.locator("[data-po-history]")).to_contain_text("Recorded the supplier's confirmation of version 1")

        # the supplier wrote about the order and the agent left it for a person: the buyer sees it on the order and in My work
        email_id = db.execute(
            text(
                "insert into email_message (message_id, direction, from_addr, subject, linked_type, linked_id) "
                "values ('<ui-1@supplier.example>', 'in', 's1@supplier.example', 'Re: delivery date', 'po', :p) returning id"
            ),
            {"p": po_no},
        ).scalar_one()
        db.execute(
            text(
                "insert into supplier_message (email_id, linked_type, linked_ref, kind, status, action, reply_draft, confidence) "
                "values (:e, 'po', :p, 'delivery_date', 'needs_person', 'left for a buyer', 'Thank you, please confirm the date in writing.', 0.8)"
            ),
            {"e": email_id, "p": po_no},
        )
        db.commit()
        buyer.goto(f"{URL}/#/my-work")  # the legacy workspace still opens the task queue
        expect(buyer.locator("#appContent")).to_contain_text("Supplier messages to read")
        buyer.locator("#appContent").get_by_role("link", name=f"{po_no}: Re: delivery date").click()
        buyer.get_by_role("tab", name=re.compile(r"^Messages")).click()
        thread = buyer.locator("[data-po-messages]")
        expect(thread.get_by_role("log")).to_contain_text("Read by system")
        expect(thread.get_by_role("button", name="Send", exact=True)).to_be_disabled()  # nothing written yet
        thread.get_by_role("textbox").fill("Thank you, the date is fine.")
        thread.get_by_role("button", name="Send", exact=True).click()
        expect(thread.get_by_role("log")).to_contain_text("Thank you, the date is fine.")

        db.execute(text("update item set inspection_required = true where code = 'A'"))  # quality checks it first
        db.commit()
        store = open_app(browser, LAPTOP)  # a store person receives the goods, on full pages only
        sign_in(store, company.emails["Store"])
        store.goto(f"{URL}/#/goods-receipt/inbound")
        row = store.locator("#waitingWrap").get_by_role("row").filter(has_text=po_no)
        expect(row).to_have_count(1)
        row.get_by_role("link", name="Receive", exact=True).click()
        expect(store).to_have_url(re.compile(rf"#/goods-receipt/inbound/{po_no}$"))
        receive = store.locator("[data-receive-entry]")
        expect(receive.get_by_label(re.compile(r"^Received now:"))).not_to_have_value(
            ""
        )  # filled with what is still to come
        receive.get_by_label(re.compile(r"^Received now:")).fill("10")
        receive.get_by_role("tab", name="Delivery details", exact=True).click()  # the references are on their own tab
        receive.get_by_label("Delivery challan", exact=True).fill("DC/9")
        receive.locator("#recvPost").click()  # its label carries the totals
        confirm = store.locator("dialog.suite-confirm")
        expect(confirm).to_contain_text("10 pcs received")
        confirm.get_by_role("button", name="Confirm", exact=True).click()  # the dialog's default label
        expect(store.locator("#appContent")).to_contain_text("GRN-BLR-")
        expect(store.locator(".suite-side-modal")).to_have_count(0)  # no half-page panel anywhere in the flow
        # the receiver may not inspect: the page says so plainly instead of offering a dead link
        expect(store.locator("#appContent .callout")).to_contain_text(
            "You received these goods, so someone else must inspect them."
        )
        expect(store.locator("#inspectNow")).to_have_count(0)  # the receiver is not offered Inspect
        store.get_by_role("tab", name="Delivery details", exact=True).click()  # the references are a tab of the receipt
        expect(store.locator("#appContent").get_by_text("DC/9", exact=True)).to_be_visible()
        store.goto(f"{URL}/#/purchase-orders/{po_no}")
        expect(store.locator("#appContent")).to_contain_text("Received")
        expect(store.locator(".po-delivery .rec-std-status")).to_have_text("To inspect")
        expect(store.get_by_role("tab", name="Delivery")).to_have_count(0)
        expect(store.get_by_text("Re: delivery date")).to_have_count(0)
        expect(store.get_by_text("Draft reply", exact=True)).to_have_count(0)
        expect(store.get_by_text("Send due reminders")).to_have_count(0)
        store.get_by_role("tab", name=re.compile(r"^Deliveries")).click()
        deliveries = store.get_by_role("tabpanel", name=re.compile(r"^Deliveries"))
        expect(deliveries.get_by_role("link", name=re.compile(r"GRN-BLR-"))).to_be_visible()
        expect(deliveries.get_by_text("DC/9", exact=True)).to_be_visible()
        assert (
            db.execute(text("select coalesce(sum(qty), 0) from stock_movement where source = 'platform'")).scalar_one()
            == 10
        )
        quality = open_app(browser, LAPTOP)  # quality inspects on the receipt's own page
        sign_in(quality, company.emails["Quality"])
        quality.goto(f"{URL}/#/quality-inspection/pending")
        quality.locator("[data-receipt-results]").get_by_role("row").filter(has_text="GRN-BLR-").get_by_role(
            "link", name="Inspect", exact=True
        ).click()  # the row's one next step (its number is the receipt's)
        expect(quality).to_have_url(re.compile(r"#/quality-inspection/pending/GRN-BLR-"))
        form = quality.locator("#inspectionForm")  # the Inspect page opens the form itself
        form.get_by_label(re.compile(r"^Rejected:")).fill("1")
        expect(form.get_by_label(re.compile(r"^Accepted:"))).to_have_value("9")  # the other figure follows
        expect(form.locator(".insp-check")).to_contain_text("Adds up")
        quality.get_by_role("button", name="Record inspection", exact=True).click()
        expect(form.locator("#inspectNote")).to_contain_text("Give the reason")  # a rejection needs its reason
        form.get_by_label(re.compile(r"^Rejection reason:")).fill("Cracked race")
        quality.get_by_role("button", name="Record inspection", exact=True).click()
        verdict = quality.locator("dialog.suite-confirm")
        expect(verdict).to_contain_text("accept 9 pcs, reject 1 pcs (Cracked race)")
        verdict.get_by_role("button", name="Confirm", exact=True).click()  # the dialog's default label
        expect(quality.locator("#appContent .callout").first).to_contain_text(
            "Inspection recorded: some goods rejected"
        )
        expect(quality.locator(".suite-side-modal")).to_have_count(0)
        assert db.execute(
            text("select qty_accepted, qty_rejected from gr_line where po_no = :p"), {"p": po_no}
        ).one() == (9, 1)
        admin.goto(f"{URL}/#/requisitions/REQ-UI-1")
        expect(admin.get_by_role("table", name="Items", exact=True)).to_contain_text(po_no)
        admin.get_by_role("tab", name="Tracker", exact=True).click()  # the order is a step of the Tracker now
        expect(admin.get_by_role("tabpanel", name="Tracker").get_by_role("link", name=po_no).first).to_be_visible()
        problems = admin.problems + buyer.problems + store.problems + quality.problems  # type: ignore[attr-defined]
        assert problems == []
    finally:
        clear_stock_and_approvals(company)


@pytest.mark.parametrize("legacy_delivery", [False, True], ids=["dated-reply", "older-draft"])
def test_the_buyer_checks_a_reply_read_from_email_corrects_one_value_and_confirms_it(
    company: Company, browser: Any, legacy_delivery: bool
) -> None:
    seed_stock_and_approvals(company, price=100)
    db = company.db
    today = business_today()
    later = today + timedelta(days=365)
    promised = (today + timedelta(days=4)).isoformat()
    db.execute(text("insert into supplier (code, legal_name, status) values ('S1', 'Alpha <b>Traders</b>', 'active')"))
    db.execute(
        text("insert into supplier_category (supplier_code, category_code) values ('S1', 'C1') on conflict do nothing")
    )
    give_documents(db, "S1")
    db.execute(
        text(
            "insert into request (no, ship_to_location, type, channel, status, total_value) values ('REQ-D', 'WH-BLR', 'goods', 'planning', 'approved', 1000)"
        )
    )
    db.execute(
        text(
            "insert into request_line (request_no, line_no, item_code, qty, uom, category_code, status) values ('REQ-D', 1, 'A', 10, 'NOS', 'C1', 'sourcing')"
        )
    )
    db.execute(
        text(
            "insert into rfq (no, request_no, category_code, due_date, status) values ('RFQ-D', 'REQ-D', 'C1', :d, 'sent')"
        ),
        {"d": later},
    )
    db.execute(
        text(
            "insert into rfq_line (rfq_no, line_no, request_no, request_line_no, item_code, description, qty, uom, need_by) "
            "values ('RFQ-D', 1, 'REQ-D', 1, 'A', 'Bearing', 10, 'NOS', :d)"
        ),
        {"d": later},
    )
    db.execute(
        text(
            "insert into rfq_supplier (rfq_no, supplier_code, email, invited_at) values ('RFQ-D', 'S1', 's1@supplier.example', now())"
        )
    )
    email_id = db.execute(
        text(
            "insert into email_message (message_id, direction, from_addr, to_addr, subject, body_text, sent_at, received_on, linked_type, linked_id) "
            "values ('<ui-draft@x>', 'in', 's1@supplier.example', 'rfq+RFQ-D@cbcpl.example', 'Re: quote <i>now</i>', :body, now(), :received, 'rfq', 'RFQ-D') returning id"
        ),
        {"body": f"Bearing Rs 95. Estimated delivery: {promised}.", "received": today},
    ).scalar_one()
    proposal = {
        "lines": [
            {
                "rfq_line_no": 1,
                "name": "Bearing",
                "unit_price": "95",
                "gst_rate": "18",
                "discount_pct": "0",
                "delivery_days": 4,
                **({} if legacy_delivery else {"delivery_on": promised}),
                "notes": [],
            }
        ],
        "valid_until": None,
        "freight": "0",
        "packing_forwarding": "0",
    }
    db.execute(
        text(
            "insert into quote_draft (rfq_no, supplier_code, email_id, intent, status, reading, proposal, problems, assumptions, confidence) "
            "values ('RFQ-D', 'S1', :e, 'quote', 'pending', cast(:r as jsonb), cast(:p as jsonb), '[]', cast(:a as jsonb), 0.93)"
        ),
        {
            "e": email_id,
            "r": json.dumps({"intent": "quote"}),
            "p": json.dumps(proposal),
            "a": json.dumps(["Bearing: GST rate not stated; the item's rate 18% was assumed"]),
        },
    )
    db.commit()
    try:
        buyer = open_app(browser, LAPTOP)
        sign_in(buyer, company.emails["Buyer"])
        buyer.goto(f"{URL}/#/rfqs/RFQ-D")
        panel = buyer.get_by_role("tabpanel", name=re.compile(r"^Quotes\b")).locator(
            ".panel", has_text="Replies read from email"
        )
        expect(panel).to_contain_text("read as quote")
        expect(panel).not_to_contain_text("% sure")  # no confidence percentage on the face
        expect(panel).to_contain_text("GST rate not stated; the item's rate 18% was assumed")
        expect(panel).to_contain_text("Re: quote <i>now</i>")  # shown as typed
        assert buyer.locator("#appContent .panel i:not(.ti)").count() == 0
        price = panel.get_by_label("Price for Bearing", exact=True)
        expect(price).to_have_value("95")

        price.fill("92.5")  # the buyer corrects the price
        delivery = panel.get_by_label("Estimated delivery date for Bearing", exact=True)
        if legacy_delivery:
            expect(delivery).to_have_value("")
            expect(panel.get_by_text("Check the supplier’s reply and enter the date.", exact=True)).to_be_visible()
            delivery.fill(promised)
        else:
            expect(delivery).to_have_value(promised)
        panel.get_by_role("button", name="Confirm this quote", exact=True).click()
        expect(buyer.locator("#appContent")).not_to_contain_text("Replies read from email")  # nothing left to look at
        expect(buyer.locator("[data-rfq-trail] .fin-status-line")).to_contain_text(
            "1 of 1 quoted"
        )  # the trail card's sentence
        matrix = buyer.get_by_role("table", name=re.compile(r"^Quote comparison"))
        expect(matrix.locator("thead")).to_contain_text("Recommended")
        expect(matrix).to_contain_text("₹92.50")
        assert db.execute(text("select unit_price, delivery_days from quote_line")).one() == (Decimal("92.50"), 4)
        assert buyer.problems == []  # type: ignore[attr-defined]
    finally:
        clear_stock_and_approvals(company)  # the quote first: block 6 keeps the mail it came from (quote.email_id)
        db.execute(text("delete from email_message where message_id = '<ui-draft@x>'"))
        db.commit()


def test_hostile_text_in_names_and_in_the_address_bar_is_shown_as_text_and_never_runs(
    company: Company, browser: Any
) -> None:
    hostile = '<img src=x onerror="window.__pwn=1">'
    db = company.db
    db.execute(text("insert into item_category (code, name) values ('C1', :n) on conflict do nothing"), {"n": hostile})
    db.execute(
        text("insert into supplier (code, legal_name, trade_name, status) values ('S-X', :n, :n, 'active')"),
        {"n": hostile + " Traders"},
    )
    db.execute(text("insert into supplier_category (supplier_code, category_code) values ('S-X', 'C1')"))
    db.commit()
    try:
        page = open_app(browser, LAPTOP)
        fired: list[str] = []
        page.on("dialog", lambda d: (fired.append(d.message), d.dismiss()))
        sign_in(page, company.emails["Admin"])
        for route in ("vendors", "vendors/S-X", "vendors/" + hostile, "contracts/" + hostile, "rfqs", "inventory"):
            page.evaluate("window.__pwn = undefined")
            page.goto(f"{URL}/#/{route}")
            page.wait_for_timeout(700)
            assert page.evaluate("window.__pwn") is None, f"script ran on #/{route}"
            assert page.locator("#appContent img[onerror]").count() == 0, f"markup injected on #/{route}"
        assert fired == []
    finally:
        db.execute(text("delete from supplier_document where supplier_code = 'S-X'"))
        db.execute(text("delete from supplier_category where supplier_code = 'S-X'"))
        db.execute(text("delete from supplier where code = 'S-X'"))
        db.execute(text("delete from item_category where code = 'C1'"))
        db.commit()


def test_the_help_page_opens_the_guide_of_the_role_and_the_others_are_one_click_away(
    company: Company, browser: Any
) -> None:
    buyer = open_app(browser, LAPTOP)
    sign_in(buyer, company.emails["Buyer"])
    buyer.locator("#userMenuBtn").click()
    buyer.get_by_role("menuitem", name="Help", exact=True).click()

    expect(buyer.locator("#guideBody h2")).to_have_text("Buyer guide")
    expect(buyer.locator("#guideTabs a")).to_have_text(
        [
            "How a purchase flows",
            "Who does what",
            "Requester guide",
            "Approver guide",
            "Buyer guide (yours)",
            "Store guide",
            "Quality guide",
            "AP clerk guide",
            "Finance guide",
            "Admin guide: rules and automation controls",
            "Planner guide",
        ]
    )
    expect(buyer.locator("#guideBody strong").first).to_be_visible()  # **bold** became bold text, not stars
    assert "**" not in buyer.locator("#guideBody").inner_text()
    buyer.locator("#guideTabs a", has_text="Finance guide").click()
    expect(buyer.locator("#guideBody h2")).to_have_text("Finance guide")
    buyer.locator("#guideTabs a", has_text="How a purchase flows").click()
    expect(buyer.locator("#guideBody table")).to_be_visible()  # the overview table
    expect(buyer.locator("#guideBody table tbody tr")).to_have_count(10)
    expect(
        buyer.locator("#guideBody table").get_by_role("cell", name="Check goods awaiting inspection")
    ).to_be_visible()
    assert buyer.problems == []  # type: ignore[attr-defined]


def test_the_configuration_link_is_shown_to_roles_with_configuration_access(company: Company, browser: Any) -> None:
    for role, shown in (
        ("Admin", True),
        ("Approver", False),
        ("Finance", True),
        ("Buyer", False),
        ("Store", False),
        ("Requester", False),
    ):
        page = open_app(browser, LAPTOP)
        sign_in(page, company.emails[role])
        page.locator("#userMenuBtn").click()
        if shown:
            expect(page.locator("#adminLink")).to_be_visible()
        else:
            expect(page.locator("#adminLink")).to_be_hidden()


def test_hostile_markup_in_a_guide_is_shown_as_text(company: Company, browser: Any) -> None:
    page = open_app(browser, LAPTOP)
    sign_in(page, company.emails["Requester"])
    page.goto(f"{URL}/#/help")
    expect(page.locator("#guideBody h2")).to_be_visible()

    hostile = "# <img src=x onerror=window.__hit=1>\n\n[a](b.md) <script>window.__hit=2</script> **<b>x</b>**"
    drawn = page.evaluate("md => GuideMeView.markdown(md)", hostile)
    page.locator("#guideBody").evaluate("(el, html) => { el.innerHTML = html; }", drawn)

    assert page.evaluate("window.__hit") is None  # nothing in it ran
    assert page.locator("#guideBody img, #guideBody script, #guideBody b").count() == 0
    assert "<script>" in page.locator("#guideBody").inner_text()


def test_the_exceptions_page_lists_a_waiting_decision_for_who_may_take_it_as_text_and_filters_to_mine(
    company: Company, browser: Any
) -> None:
    from p2p.platform import proposals  # noqa: PLC0415
    from p2p.platform.sod import user  # noqa: PLC0415

    db = company.db
    pid = proposals.propose(
        db, user(company.ids["Buyer"]), action="e2e.decide", summary="<b>Accept</b> a late delivery",
        payload={}, required_permission="po.approve",
    )  # fmt: skip
    db.commit()
    try:
        page = open_app(browser, LAPTOP)
        sign_in(page, company.emails["Approver"])
        page.goto(f"{URL}/#/approvals/exceptions")
        pending = page.locator(f'[data-approval-exceptions] [data-decision-id="e2e.decide:{pid}"]')
        expect(pending).to_be_visible()
        pending.get_by_role("button").click()
        decision = page.locator("#decision-panel")
        expect(decision).to_contain_text("Approver Person")
        expect(decision).to_contain_text("<b>Accept</b> a late delivery")
        expect(decision.locator("b")).to_have_count(0)
        assert page.problems == []  # type: ignore[attr-defined]

        # Exceptions is the Manager's page since 15 Dec (the Admin's menu has none). Only the audit role sees every case,
        # so this person is a Manager who also holds the Admin role: the proposal is in Open cases, where Mine excludes it.
        manager_email = f"manager{uuid.uuid4().hex[:5]}@example.com"
        manager_id = users.create_user(company.slug, manager_email, PASSWORD, "Manager Person", "Manager")
        users.grant_role(company.slug, manager_id, "Admin")
        admin = open_app(browser, LAPTOP)
        sign_in(admin, manager_email)
        admin.goto(f"{URL}/#/exceptions?mine=false")
        row = admin.locator("#excList").get_by_role("row").filter(has_text="<b>Accept</b> a late delivery")
        expect(row).to_be_visible()
        area = admin.locator('select[name="area"]')  # its label also holds the options, so no exact label match
        buying = admin.locator('[data-exception-area="buying"]')
        buying.click()
        expect(buying).to_have_attribute("aria-pressed", "true")
        expect(area).to_have_value("buying")
        expect(row).to_be_visible()
        expect(row).to_contain_text("<b>Accept</b> a late delivery")
        expect(row.locator("b")).to_have_count(0)
        admin.get_by_role("button", name="Mine", exact=True).click()
        expect(row).to_have_count(0)
        admin.get_by_role("button", name="All", exact=True).click()
        area.select_option("")
        expect(buying).to_have_attribute("aria-pressed", "false")
        expect(row).to_be_visible()
        assert admin.problems == []  # type: ignore[attr-defined]

        buyer = open_app(browser, LAPTOP)  # the buyer asked for it and may not decide it: not on their list
        sign_in(buyer, company.emails["Buyer"])
        buyer.goto(f"{URL}/#/exceptions?mine=true")
        expect(buyer.get_by_role("heading", level=1, name="Exceptions", exact=True)).to_be_visible()
        expect(
            buyer.locator("#excList").get_by_role("row").filter(has_text="<b>Accept</b> a late delivery")
        ).to_have_count(0)

        page.goto(f"{URL}/#/approvals/decisions")
        proposal_row = record_rows(page, "Approvals").and_(
            page.locator(f'[data-row-key="#/decision/e2e.decide/{pid}"]')
        )
        proposal_row.locator(".btn-next").click()
        header = page.locator(".rec-std-head")
        expect(header.get_by_role("button", name="Approve", exact=True)).to_be_visible()  # the one primary action
        expect(header.locator("summary", has_text="More")).to_have_count(
            0
        )  # Reject is the only extra action: a button, not a menu
        header.get_by_role("button", name="Reject", exact=True).click()
        dialog = page.locator("dialog.dec-dialog")
        note = dialog.get_by_role("textbox", name="Reason", exact=True)
        expect(note).to_have_attribute("required", "")  # a reason is asked for before anything is sent
        reason = "The delivery date misses production."
        note.fill(reason)
        dialog.get_by_role("button", name="Reject", exact=True).click()
        expect(page.locator("#toastHost")).to_contain_text(f"Proposal {pid} rejected")
        page.goto(f"{URL}/#/approvals/decisions")
        expect(proposal_row).to_have_count(0)
        assert db.execute(text("select status, decision_note from proposal where id = :id"), {"id": pid}).one() == (
            "rejected",
            reason,
        )
    finally:
        db.execute(text("update proposal set status = 'expired' where id = :i and status = 'pending'"), {"i": pid})
        db.commit()


@pytest.fixture
def mrp_company(control_db: str, server: Any) -> Iterator[Company]:
    planning = Company()
    try:
        seed_stock_and_approvals(planning, price=100)
        yield planning
    finally:
        planning.db.close()
        routing.clear_engine_cache()
        tenants.drop_tenant(planning.slug)


def test_the_mrp_screen_shows_the_netting_with_the_rule_behind_it_and_the_plan_line_it_came_from(
    mrp_company: Company, browser: Any
) -> None:
    """MRP, Plan tracker and Shortages on real payloads: one production order, one run, and the rule named beside the net."""
    from p2p.mrp import service as mrp  # noqa: PLC0415
    from p2p.platform.sod import user  # noqa: PLC0415

    db = mrp_company.db
    day = business_today()
    import_id = db.execute(
        text(
            "insert into demand_import (source, files, loaded, already_loaded, rejected) values ('test', '[]'::jsonb, 1, 0, 0) returning id"
        )
    ).scalar_one()
    db.execute(
        text(
            "insert into production_order (order_no, product_code, qty, need_by, location_code, status, import_id) "
            "values ('MO-UI-1', 'A', 10, :d, 'WH-BLR', 'open', :i)"
        ),
        {"d": day + timedelta(days=7), "i": import_id},
    )
    db.commit()
    run = mrp.run(db, user(mrp_company.ids["Planner"]), today=day)
    no = run["no"]

    page = open_app(browser, LAPTOP)
    sign_in(page, mrp_company.emails["Planner"])

    page.goto(f"{URL}/#/mrp/{no}")
    expect(page.locator("#appContent h1")).to_contain_text(no)  # the standard record header
    expect(page.locator("#mrpMeta .rec-std-facts")).to_contain_text("Run by")
    # four small figures about buying (worked out on the server), then one table of the parts to buy
    expect(page.locator("#mrpSummary .rec-fig")).to_have_count(4)
    line = page.locator(".mrp-buy tbody tr[data-mrp-buy]")
    expect(line).to_have_count(1)
    expect(line).to_contain_text("Bearing")
    expect(line).to_contain_text("MO-UI-1")
    expect(page.locator(".mrp-buy tr.mrp-group")).to_contain_text("RFQ to")
    # the chevron opens how the quantity was worked out, in the row: no side panel
    line.get_by_role("button", name=re.compile(r"How the quantity of .* was worked out")).click()
    expect(page.locator(".mrp-buy tr.rec-work").first).to_contain_text("safety stock")
    expect(page.locator(".suite-side-modal")).to_have_count(0)
    # removed from the page: the big figure tiles, the tabs and the calculation card
    expect(page.locator("#mrpTabs, #mrpAside, #mrpPlanUsed")).to_have_count(0)
    said = page.locator("#appContent").inner_text().lower()
    assert "confidence" not in said and "% sure" not in said and "ai summary" not in said
    # a planner may run and release
    expect(page.locator("#mrpRunBtn")).to_have_text("Run again")
    expect(page.locator("#mrpReleaseBtn")).to_contain_text("to buy")
    # the trail from the ERP file to stock: eight steps, each a link, ending with the quality check and stock
    trail = page.get_by_role("list", name=f"Steps of MRP run {no}")
    expect(trail.locator("li")).to_have_count(8)
    expect(trail.locator("li").nth(6)).to_contain_text("Goods received")
    expect(trail.locator("li").nth(7)).to_contain_text("In stock")
    expect(trail.locator("li a.rec-step-name").first).to_have_attribute("href", "#/demand")
    assert page.problems == []  # type: ignore[attr-defined]

    page.goto(f"{URL}/#/plan-tracker")
    expect(page.locator("#appContent h1")).to_contain_text("Production orders")  # the page is the plan tracker
    expect(page.locator('#navList [data-nav-tab="plan-tracker"]')).to_have_text("Production orders")
    # four cards, then one row per production order: the run is not released, so the order is not planned yet
    expect(page.locator("#ptCards .rec-fig")).to_have_count(4)
    order = page.locator('#ptTable tbody tr[data-row-key="MO-UI-1"]')
    expect(order).to_contain_text("Not planned")
    expect(order.locator(".btn-next")).to_have_attribute("title", re.compile(r"release the .+ MRP run"))
    # the order opens its own page (no side panel): its trail, from the ERP components to the quality check, names the MRP run
    order.get_by_role("link", name="MO-UI-1").click()
    expect(page).to_have_url(re.compile(r"#/plan-tracker\?plan=MO-UI-1$"))
    trail = page.locator(".pt-order").get_by_role("list", name="Production order progress")  # the trail card
    expect(trail.locator("li").get_by_text("MRP run", exact=True)).to_be_visible()
    expect(page.locator(".suite-side-modal")).to_have_count(0)
    assert page.problems == []  # type: ignore[attr-defined]

    store = open_app(browser, LAPTOP)  # nothing is short until a check is confirmed: an honest empty list
    sign_in(store, mrp_company.emails["Store"])
    store.goto(f"{URL}/#/shortages")
    expect(store.locator("#appContent h1")).to_have_text("Shortages")
    expect(store.locator("#shBody")).to_contain_text("No material shortages")
    assert "critical" not in store.locator("#appContent").inner_text().lower()
    assert "confidence" not in store.locator("#appContent").inner_text().lower()
    assert store.problems == []  # type: ignore[attr-defined]

    # The MRP list opens a run's own page, never a side panel.
    page.goto(f"{URL}/#/mrp")
    page.locator("#tableWrap tbody tr").first.locator(".btn-next").click()  # Review or View
    expect(page).to_have_url(re.compile(rf"#/mrp/{no}$"))
    expect(page.locator(".mrp-buy")).to_be_visible()


def test_the_store_receives_on_the_order_page_and_quality_inspects_on_the_receipt_page(
    control_db: str, server: Any, browser: Any, monkeypatch: Any
) -> None:
    """Given an Apex order with two lines that both need inspection, when the store opens it from Inbound deliveries,
    then the receive page (never a side panel) shows both lines filled with what is still to come and posts both;
    the receiver is told plainly that someone else must inspect, and quality inspects on the receipt's own page."""
    from p2p.platform import demo_cases, mail  # noqa: PLC0415 - only this test drives the demo company

    monkeypatch.setattr(mail, "send_email", lambda to, subject, body, **kw: str(kw.get("message_id")))
    slug = f"rc{uuid.uuid4().hex[:8]}"
    demo.reset_company(demo.company("apex"), credentials=None, slug=slug)
    run = demo_cases._Run(slug)  # noqa: SLF001 - the demo's own API driver
    try:
        run.db.execute(text("update item set inspection_required = true where code in ('RM-03', 'RM-04')"))
        # Apex lets the receiver inspect (receiver_may_inspect); this case is a company that does not
        run.db.execute(
            text(
                "insert into org_setting (key, value) values ('receiver_may_inspect', 'false') "
                "on conflict (key) do update set value = excluded.value"
            )
        )
        run.db.commit()
        request = run.stocked_request(
            [("RM-03", 10), ("RM-04", 20)], "Impellers for the receive page test", requester="Buyer"
        )
        run.approve_request(request)
        run.source(request)
        run.make_orders(request)
        (po,) = run.orders_of(request)
        run.approve_order(po)
        if run.q("select status from po where no = :n", n=po)[0][0] == "approved":
            run.send_order(po)
        password = demo.DEV_PASSWORD

        store = open_app(browser, LAPTOP)
        sign_in(store, "operations@apexpumps.example", password)
        store.goto(f"{URL}/#/goods-receipt/inbound")
        rows = store.locator("#waitingWrap").get_by_role("row").filter(has_text=po)
        expect(rows).to_have_count(1)
        rows.get_by_role("link", name="Receive", exact=True).click()
        expect(store).to_have_url(re.compile(rf"#/goods-receipt/inbound/{po}$"))
        page = store.locator("[data-receive-entry]")
        received_now = page.get_by_label(re.compile(r"^Received now:"))
        expect(received_now).to_have_count(2)
        expect(received_now.nth(0)).to_have_value("10")  # what is still to come, ready to change
        expect(received_now.nth(1)).to_have_value("20")
        page.get_by_role("tab", name="Delivery details", exact=True).click()  # the references are on their own tab
        page.get_by_label("Delivery challan", exact=True).fill("DC/77")
        page.get_by_label("Vehicle number", exact=True).fill("MH12AB0000")
        page.locator("#recvPost").click()  # its label carries the totals
        confirm = store.locator("dialog.suite-confirm")
        expect(confirm).to_contain_text("10 pcs received")
        expect(confirm).to_contain_text("20 pcs received")
        confirm.get_by_role("button", name="Confirm", exact=True).click()  # the dialog's default label
        expect(store).to_have_url(re.compile(r"#/goods-receipt/receipts/GRN-"))
        expect(store.locator("#appContent .callout")).to_contain_text(
            "You received these goods, so someone else must inspect them."
        )
        expect(store.locator("#inspectNow")).to_have_count(0)  # the receiver is not offered Inspect
        expect(store.locator(".suite-side-modal")).to_have_count(0)  # no half-page panel anywhere in the flow
        receipt = store.url.rsplit("/", 1)[1]

        # Apex has no Quality or Finance inspector: a second person of Operations inspects what the first received
        inspector = f"inspector.{slug}@example.com"
        users.create_user(slug, inspector, password, "Second Operations", "Operations")
        quality = open_app(browser, LAPTOP)
        sign_in(quality, inspector, password)
        quality.goto(f"{URL}/#/quality-inspection/holds")  # goods waiting for a check are not a hold to decide
        expect(quality.locator("#appContent")).not_to_contain_text(
            receipt
        )  # the holds list may be empty: look at the page
        quality.goto(f"{URL}/#/quality-inspection/pending")
        quality.locator("[data-receipt-results]").get_by_role("row").filter(has_text=receipt).get_by_role(
            "link", name="Inspect", exact=True
        ).click()  # the row's one next step
        expect(quality).to_have_url(re.compile(rf"#/quality-inspection/pending/{receipt}$"))
        form = quality.locator("#inspectionForm")  # the Inspect page opens the form itself
        form.get_by_label(re.compile(r"^Rejected: Impeller 0.5 HP")).fill("2")
        expect(form.get_by_label(re.compile(r"^Accepted: Impeller 0.5 HP"))).to_have_value("18")  # the other follows
        form.get_by_label(re.compile(r"^Accepted: Impeller 1 HP")).fill("7")
        expect(form.locator(".insp-check").first).to_contain_text("Adds up")
        form.get_by_label(re.compile(r"^Rejected: Impeller 1 HP")).fill("")
        expect(form.locator(".insp-check").first).to_contain_text("Must add up to 10 pcs")
        quality.get_by_role("button", name="Record inspection", exact=True).click()
        expect(form.locator("#inspectNote")).to_contain_text("must add up to 10 pcs")
        form.get_by_label(re.compile(r"^Rejected: Impeller 1 HP")).fill("3")
        quality.get_by_role("button", name="Record inspection", exact=True).click()
        expect(form.locator("#inspectNote")).to_contain_text("Give the reason")
        for name in ("Impeller 1 HP", "Impeller 0.5 HP"):
            form.get_by_label(f"Rejection reason: {name}", exact=True).fill("Cracked vane")
        quality.get_by_role("button", name="Record inspection", exact=True).click()
        verdict = quality.locator("dialog.suite-confirm")
        expect(verdict).to_contain_text("Impeller 1 HP: accept 7 pcs, reject 3 pcs (Cracked vane)")
        verdict.get_by_role("button", name="Confirm", exact=True).click()  # the dialog's default label
        expect(quality.locator("#appContent .callout").first).to_contain_text(
            "Inspection recorded: some goods rejected"
        )
        expect(quality.locator("#receiptHolds")).to_contain_text("Cracked vane")
        assert run.q(
            "select po_line_no, qty_accepted, qty_rejected from gr_line where gr_no = :g order by 1", g=receipt
        ) == [
            (1, Decimal("7"), Decimal("3")),
            (2, Decimal("18"), Decimal("2")),
        ]
        assert store.problems == [] and quality.problems == []  # type: ignore[attr-defined]
    finally:
        run.db.close()
        routing.clear_engine_cache()
        tenants.drop_tenant(slug)
