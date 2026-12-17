"""Browser tests of the main app (Playwright, headless Chromium) against the real API.

They check that login works, navigation follows the role, money shows in lakh and
crore, an approval can be decided, and that no page scrolls sideways on a 1366 px laptop or a 390 px phone.
"""

import os
import re
import subprocess
import sys
import time
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from decimal import Decimal
from pathlib import Path
from typing import Any

import httpx
import pytest
from sqlalchemy import text
from sqlalchemy.orm import Session

from p2p.config import REPO_ROOT
from p2p.platform import audit, company_state, proposals, routing, tenants, users
from p2p.platform.sod import Actor
from p2p.platform.tokens import create_access_token
from p2p.rules import engine as rules

pytest.importorskip("playwright")
from playwright.sync_api import Locator, Page, expect, sync_playwright  # noqa: E402

# A slow machine (the full suite also loads OCR models) must not turn into a false failure.
expect.set_options(timeout=20_000)

APP = REPO_ROOT / "ui" / "index.html"
PORT = int(os.environ.get("P2P_WEB_TEST_PORT", "18080"))  # a second run at the same time sets its own
URL = f"http://127.0.0.1:{PORT}"
ADMIN = f"{URL}/admin"  # the old entry point redirects to Configuration
PASSWORD = "correct horse battery"
SHOTS = Path(os.environ["SHOT_DIR"]) if os.environ.get("SHOT_DIR") else None
LAPTOP = {"width": 1366, "height": 768}
PHONE = {"width": 390, "height": 844}

pytestmark = pytest.mark.skipif(not APP.is_file(), reason="the main app is missing")


@pytest.fixture(scope="module")
def server(control_db: str) -> Iterator[subprocess.Popen[bytes]]:
    with serve() as proc:
        yield proc


@contextmanager
def serve(*, business_day: str = "") -> Iterator[subprocess.Popen[bytes]]:
    try:
        httpx.get(f"{URL}/api/health", timeout=1)
        pytest.exit(f"port {PORT} is already in use (another test run?): set P2P_WEB_TEST_PORT", returncode=3)
    except httpx.HTTPError:
        pass  # free, as it should be: otherwise the tests would talk to another run's server and database
    proc = subprocess.Popen(  # noqa: S603
        [sys.executable, "-m", "uvicorn", "p2p.main:app", "--port", str(PORT), "--log-level", "warning"],
        cwd=REPO_ROOT / "backend",
        env={
            **os.environ,
            "EXTRA_MODULES": "web_test_support",
            "PYTHONPATH": str(REPO_ROOT / "tests"),
            "P2P_WEB_TEST_DAY": business_day,
        },
    )
    deadline = time.time() + 90  # a busy machine can take over 30 s to start
    while time.time() < deadline and proc.poll() is None:
        try:
            if httpx.get(f"{URL}/api/health", timeout=1).status_code == 200:
                break
        except httpx.HTTPError:
            time.sleep(0.3)
    else:
        proc.terminate()
        pytest.fail("the API did not start")
    try:
        yield proc
    finally:
        proc.terminate()
        proc.wait(timeout=10)


class Company:
    def __init__(self) -> None:
        self.slug = "t" + uuid.uuid4().hex[:8]
        tenants.create_tenant(self.slug, "Demo Engineering Pvt Ltd", load_reference=False)
        # a working company: a new one starts in setup, where the screens lock buying actions
        company_state.move(self.slug, "live", actor=audit.SYSTEM, reason="browser test company", path="demo")
        self.db = Session(routing.engine_for(self.slug))
        self.emails: dict[str, str] = {}
        self.ids: dict[str, int] = {}
        for role in (
            "Admin",
            "Finance",
            "Requester",
            "Buyer",
            "Approver",
            "Store",
            "Planner",
            "AP",
            "Quality",
        ):
            self.emails[role] = f"{role.lower()}{uuid.uuid4().hex[:5]}@example.com"
            uid = users.create_user(self.slug, self.emails[role], PASSWORD, f"{role} Person", role)
            self.ids[role] = uid
            if role == "Finance":
                users.set_limit(self.slug, uid, "payment_run", Decimal("50000000"))
        from test_rules_engine import approval_table  # noqa: PLC0415

        admin = Actor("user", "1")
        rules.save_draft(self.db, "approval", approval_table(), admin)
        rules.publish(self.db, "approval", admin)
        self.db.execute(text("insert into app_setting (key, value) values ('launch_in_focus_mode', 'false')"))
        self.db.commit()
        self.release_proposal = proposals.propose(
            self.db,
            Actor("agent", "payments"),
            action="test.web_release",
            summary="Release payment for INV-77",
            payload={"invoice": "INV-77"},
            required_permission="payment.approve",
            document="payment_run",
            value=Decimal("1250000"),
            risk="high",
        )


@pytest.fixture(scope="module")
def company(control_db: str, server: subprocess.Popen[bytes]) -> Iterator[Company]:
    c = Company()
    yield c
    c.db.close()
    routing.clear_engine_cache()


@pytest.fixture(scope="module")
def browser() -> Iterator[Any]:
    with sync_playwright() as p:
        b = p.chromium.launch()
        yield b
        b.close()


def open_page(browser: Any, size: dict[str, int]) -> Page:
    page = browser.new_context(viewport=size).new_page()
    page.set_default_timeout(30_000)
    page.errors = []  # type: ignore[attr-defined]
    page.on("pageerror", lambda e: page.errors.append(str(e)))  # type: ignore[attr-defined]
    page.console_errors = []  # type: ignore[attr-defined]
    page.on("console", lambda m: page.console_errors.append(m.text) if m.type == "error" else None)  # type: ignore[attr-defined]
    return page


def wait_for_app(page: Page) -> None:
    """The name in the corner shows before the top bar's menus and the assistant are wired (the app loads its settings
    in between), so a click straight after it can do nothing on a slow machine: wait for the last of them."""
    page.wait_for_function("typeof FloatingAssistant !== 'undefined' && !!FloatingAssistant.ask")


def sign_in(page: Page, email: str) -> None:
    page.goto(URL)
    page.locator("#loginEmail").fill(email)
    page.locator("#loginPassword").fill(PASSWORD)
    page.locator("#loginButton").click()
    expect(page.locator(".user-badge .who")).to_have_text(re.compile(r"\S"))
    expect(page.locator("#loginOverlay")).to_be_hidden()
    wait_for_app(page)


def no_sideways_scroll(page: Page) -> bool:
    return bool(page.evaluate("document.documentElement.scrollWidth <= window.innerWidth"))


def shot(page: Page, name: str) -> None:
    if SHOTS:
        SHOTS.mkdir(parents=True, exist_ok=True)
        page.screenshot(path=str(SHOTS / f"{name}.png"), full_page=False)


# ---------------------------------------------------------------------------------------------


def _nav(page: Page) -> Locator:
    return page.locator("#navGroups a[data-route]")


def _open(page: Page, path: str, title: str) -> None:
    page.goto(f"{URL}/#/{path}")
    expect(page.get_by_role("heading", name=title, exact=True, level=1)).to_be_visible()


def _row(page: Page, text_in_row: str) -> Locator:
    return page.get_by_role("row").filter(has_text=text_in_row)


def _invalid(field: Locator) -> None:
    expect(field).to_have_attribute("aria-invalid", "true")


def _audit(page: Page, action: str) -> Locator:
    _open(page, "audit-jobs/audit", "Audit log")
    page.get_by_role("combobox", name="Action", exact=True).select_option(action)
    return page.get_by_role("table", name="Audit events", exact=True).locator("tbody tr[data-row-key]")


def test_login_rejects_a_wrong_password_and_accepts_the_right_one(company: Company, browser: Any) -> None:
    page = open_page(browser, LAPTOP)
    page.goto(ADMIN)
    expect(page).to_have_url(f"{URL}/#/configuration")
    page.locator("#loginEmail").fill(company.emails["Admin"])
    page.locator("#loginPassword").fill("not the password")
    page.locator("#loginButton").click()
    expect(page.locator("#loginError")).to_have_text("Wrong email or password.")

    page.locator("#loginPassword").fill(PASSWORD)
    page.locator("#loginButton").click()
    expect(page.locator("#loginOverlay")).to_be_hidden()
    expect(page.locator(".user-badge .who")).to_have_text("Admin Person")
    expect(page.get_by_role("heading", name="Users and roles", exact=True, level=1)).to_be_visible()
    expect(page.get_by_text("Demo Engineering Pvt Ltd", exact=True).first).to_be_visible()
    assert page.errors == []  # type: ignore[attr-defined]


def test_a_visitor_without_a_login_is_sent_to_the_login_page(company: Company, browser: Any) -> None:
    page = open_page(browser, LAPTOP)
    page.goto(f"{URL}/#/audit-jobs/audit")
    expect(page.locator("#loginOverlay")).to_be_visible()
    expect(page.locator("#loginEmail")).to_be_visible()
    expect(page.get_by_role("heading", name="Audit log", exact=True)).to_have_count(0)


def test_the_menu_follows_the_role(company: Company, browser: Any) -> None:
    requester = open_page(browser, LAPTOP)
    sign_in(requester, company.emails["Requester"])
    expect(_nav(requester)).to_have_text(["Dashboard", "Purchase Requisitions"])

    admin = open_page(browser, LAPTOP)
    sign_in(admin, company.emails["Admin"])
    # 15 Dec: the Admin's menu is Dashboard, Company setup, Users and roles, Rules and settings, Integrations, Audit and jobs.
    # Items and bills of material are the Planner's, the business Exceptions and the Monthly review the Manager's. Audit and
    # jobs holds six pages, so it is a disclosure button, not a link; Rules and settings is a second link of the same area.
    expect(_nav(admin)).to_have_text(["Dashboard", "Company setup", "Users and roles", "Integrations"])
    expect(admin.locator('#navGroups a[data-nav-area="configuration"]')).to_have_text(
        ["Users and roles", "Rules and settings"]
    )
    shot(admin, "laptop_home_admin")


def test_the_main_shell_keeps_one_dashboard_and_the_role_union(company: Company, browser: Any) -> None:
    email = f"multirole{uuid.uuid4().hex[:5]}@example.com"
    uid = users.create_user(company.slug, email, PASSWORD, "Multi-role Person", "Buyer")
    users.grant_role(company.slug, uid, "Requester")
    page = open_page(browser, LAPTOP)
    sign_in(page, email)

    menu = _nav(page)
    names = ["Dashboard", "Requisitions", "Suppliers"]
    expect(menu).to_have_text(names)
    expect(page.get_by_role("heading", name="Needs you now", exact=True)).to_be_visible()
    expect(page.locator(".suite-kpi-row .kpi")).to_have_count(4)
    page.locator("#userMenuBtn").click()
    expect(page.locator("#workViewOptions")).to_be_hidden()
    page.keyboard.press("Escape")
    page.keyboard.press("Control+k")
    expect(page.get_by_role("dialog", name="Assistant", exact=True)).to_be_visible()
    expect(page.locator("#floatingInput")).to_be_focused()
    expect(page.get_by_role("button", name="Which quotes are ready to compare?")).to_be_visible()
    assert page.errors == []  # type: ignore[attr-defined]


@pytest.mark.parametrize(
    ("role", "questions"),
    [
        (
            "Buyer",
            ["Which quotes are ready to compare?", "Which POs are not accepted yet?", "Cheapest supplier for…"],
        ),
        (
            "Approver",
            ["What is waiting for my approval?", "Which deliveries are at risk?", "Price variance this month?"],
        ),
        (
            "Finance",
            [
                "What do I pay this week?",
                "Which small suppliers are near their legal deadline?",
                "Which invoices are blocked and why?",
            ],
        ),
        (
            "Planner",
            ["What is short for next week's production?", "What is below reorder point?", "What arrives this week?"],
        ),
        ("Admin", ["What is switched to automatic?", "Is the company ready to go live?", "Is the emergency stop on?"]),
    ],
)
def test_ask_procureos_shows_starter_questions_for_the_signed_in_role(
    company: Company, browser: Any, role: str, questions: list[str]
) -> None:
    page = open_page(browser, LAPTOP)
    sign_in(page, company.emails[role])
    page.get_by_role("button", name="Ask ProcureOS").click()
    starters = page.get_by_role("dialog", name="Assistant", exact=True).get_by_role("group", name="Example questions")
    expect(starters.get_by_role("button")).to_have_text(questions)


def test_finance_can_open_the_bank_account_checks_from_the_sidebar(company: Company, browser: Any) -> None:
    page = open_page(browser, LAPTOP)
    sign_in(page, company.emails["Finance"])

    # Finance's sidebar is flat pages; the checks are a tab of Payments' one tab row (owner 11 Dec).
    menu = page.get_by_role("navigation", name="Main menu", exact=True)
    menu.get_by_role("link", name="Payments", exact=True).click()
    page.get_by_role("tab", name=re.compile(r"^Bank account checks"), exact=False).click()

    expect(page.get_by_role("table", name="Bank account checks")).to_be_visible()


def test_a_finance_user_sees_the_amount_in_lakh_and_can_approve(company: Company, browser: Any) -> None:
    page = open_page(browser, LAPTOP)
    sign_in(page, company.emails["Finance"])
    _open(page, "decisions", "Approvals")

    proposal = company.release_proposal
    inbox = page.get_by_role("table", name="Approvals", exact=True)
    row = inbox.locator(f'tr[data-row-key$="/{proposal}"]')
    amount = row.locator('[data-column="value"]').inner_text()
    row.locator(".btn-next").click()  # Review: the row never decides, it opens the decision page
    header = page.locator(".rec-std-head")
    approve = header.get_by_role("button", name="Approve", exact=True)  # the one primary action
    expect(approve).to_be_visible()
    decision_text = page.locator("#appContent").inner_text()
    shot(page, "laptop_approvals")

    approve.click()
    with page.expect_response(
        lambda r: r.url.endswith(f"/api/admin/proposals/{proposal}/approve") and r.request.method == "POST"
    ) as posted:
        page.locator("dialog.dec-dialog").get_by_role("button", name="Approve", exact=True).click()
    assert posted.value.ok and posted.value.json()["execution"] == "ok", posted.value.text()
    _open(page, "decisions", "Approvals")
    expect(row).to_have_count(0)
    assert page.errors == []  # type: ignore[attr-defined]
    assert re.search(r"Release payment for\s+(?:Invoice\s+)?INV-77", decision_text)
    assert re.fullmatch(r"₹\s*12,50,000\.00", amount), (
        f"The Approvals list must show the amount in full, ₹12,50,000.00 (found {amount!r})."
    )


def test_the_audit_page_shows_the_trail(company: Company, browser: Any) -> None:
    page = open_page(browser, LAPTOP)
    sign_in(page, company.emails["Admin"])
    rows = _audit(page, "rule.publish")
    rows.get_by_role("button", name="Rule · Publish", exact=True).click()
    header = page.locator("#audit-preview .suite-side-head")
    expect(header.get_by_text("approval@1", exact=True)).to_be_visible()


def test_the_decision_table_editor_opens(company: Company, browser: Any) -> None:
    page = open_page(browser, LAPTOP)
    sign_in(page, company.emails["Admin"])
    _open(page, "configuration/approvals", "Approval rules")
    page.get_by_role("tab", name="Decision tables", exact=True).click()
    tables = page.get_by_role("tabpanel", name="Decision tables", exact=True)
    tables.get_by_role("combobox", name="Table", exact=True).select_option("approval")
    expect(tables.get_by_role("table", name="Decision rows", exact=True)).to_be_visible()
    tables.get_by_role("button", name="Change", exact=True).click()
    editor = page.locator("#config-rule-editor")
    expect(editor.get_by_role("button", name="Save change", exact=True)).to_be_visible()
    editable_rows = editor.locator("[data-decision-row]")
    count = editable_rows.count()
    assert count > 0
    editor.get_by_role("button", name="Add row", exact=True).click()
    expect(editable_rows).to_have_count(count + 1)
    shot(page, "laptop_rule_editor")


@pytest.mark.parametrize("size", [LAPTOP, PHONE], ids=["laptop-1366", "phone-390"])
def test_no_page_scrolls_sideways(company: Company, browser: Any, size: dict[str, int]) -> None:
    page = open_page(browser, size)
    sign_in(page, company.emails["Admin"])
    name = "laptop" if size is LAPTOP else "phone"
    for path, title in (
        ("dashboard", "Admin Dashboard"),
        ("configuration/people-roles", "Users and roles"),
        ("configuration/approvals", "Approval rules"),
        ("configuration/automation", "Automation"),
        ("audit-jobs/audit", "Audit log"),
        ("audit-jobs/agent-runs", "Agent runs"),
        ("audit-jobs/rule-decisions", "Rule decisions"),
        ("audit-jobs/model-calls", "Model calls"),
        ("decisions", "Approvals"),
    ):
        if path == "dashboard":
            page.goto(f"{URL}/#/dashboard")
            expect(page.locator("#appContent h1")).to_be_visible()
        else:
            _open(page, path, title)
        page.wait_for_load_state("networkidle")
        assert no_sideways_scroll(page), f"{path} scrolls sideways at {size['width']} px"
        shot(page, f"{name}_{path.replace('/', '_')}")


def test_on_a_phone_the_menu_opens_from_a_button(company: Company, browser: Any) -> None:
    page = open_page(browser, PHONE)
    sign_in(page, company.emails["Admin"])
    menu = page.locator("#menuBtn")
    expect(menu).to_have_accessible_name("Open the menu")
    expect(menu).to_have_attribute("aria-expanded", "false")
    menu.click()
    expect(menu).to_have_attribute("aria-expanded", "true")
    page.get_by_role("navigation", name="Main menu", exact=True).get_by_role(
        "link", name="Users and roles", exact=True
    ).click()

    expect(page).to_have_url(f"{URL}/#/configuration/people-roles")
    expect(page.get_by_role("heading", name="Users and roles", exact=True, level=1)).to_be_visible()
    expect(page.locator("#menuBtn")).to_have_attribute("aria-expanded", "false")
    shot(page, "phone_users_after_menu")


def test_company_setup_explains_immediate_changes_and_omits_the_second_approval_queue(
    company: Company, browser: Any
) -> None:
    page = open_page(browser, LAPTOP)
    sign_in(page, company.emails["Admin"])
    _open(page, "configuration/policies", "Policies")

    days = _row(page, "Days suppliers get to quote")
    days.get_by_role("button", name="Change", exact=True).click()
    editor = page.locator("#configuration-editor")
    editor.locator('[name="value"]').fill("6")
    editor.get_by_label("Reason", exact=True).fill("Set a longer quotation window")
    editor.get_by_role("button", name="Save change", exact=True).click()
    expect(days).to_contain_text("6 working days")
    days.get_by_role("button", name="History", exact=True).click()
    history = page.locator("#policyHistory")
    expect(history).to_contain_text("Set a longer quotation window")
    history.get_by_role("button", name="Close panel", exact=True).click()
    expect(page.get_by_text("Changes waiting for a second administrator")).to_have_count(0)
    expect(
        page.get_by_text(re.compile(r"changes apply immediately.*logged and emailed to the designated contact", re.I)),
        "Configuration should say that changes apply immediately, are logged and are emailed to the designated contact.",
    ).to_be_visible()


def test_company_setup_opens_every_tab_for_the_admin(company: Company, browser: Any) -> None:
    page = open_page(browser, LAPTOP)
    sign_in(page, company.emails["Admin"])
    _open(page, "configuration", "Users and roles")  # the first page of the Configuration area
    menu = page.get_by_role("navigation", name="Main menu", exact=True)
    expect(menu.get_by_role("link", name="Rules and settings", exact=True)).to_be_visible()
    expect(page.get_by_role("button", name="Add person", exact=True).first).to_be_visible()

    # the pages of Rules and settings are a strip under each title
    menu.get_by_role("link", name="Rules and settings", exact=True).click()
    rules = page.get_by_role("navigation", name="Rules and settings", exact=True)
    expect(rules.get_by_role("link")).to_have_text(
        ["Approval rules", "Buying rules", "Policies", "Automation", "AI models", "Email"]
    )
    for name, probe in (
        ("Approval rules", "Add rule"),
        ("Buying rules", "New version"),
        ("Policies", "Tolerance history"),
        ("Automation", "Stop automation"),
        ("AI models", "Test connection"),
        ("Email", "Edit wording"),
    ):
        link = page.get_by_role("navigation", name="Rules and settings", exact=True).get_by_role(
            "link", name=name, exact=True
        )
        link.click()
        expect(link).to_have_attribute("aria-current", "page")
        expect(page.get_by_role("button", name=probe, exact=True).first).to_be_visible()

    # Company setup: the onboarding steps, the company page and the go-live checklist, one click from each other
    _open(page, "company-setup", "Company setup")
    expect(page.get_by_role("button", name="Check again", exact=True).first).to_be_visible()
    setup = page.get_by_role("navigation", name="Company setup", exact=True)
    expect(setup.get_by_role("link")).to_have_text(["Company setup", "Company", "Go-live"])
    setup.get_by_role("link", name="Go-live", exact=True).click()
    expect(page.get_by_role("button", name="Check again", exact=True).first).to_be_visible()

    _open(page, "configuration/people-roles", "Users and roles")
    expect(_row(page, "Finance Person")).to_be_visible()
    page.get_by_role("tab", name="Role permissions", exact=True).click()
    expect(
        page.get_by_role("tabpanel", name="Role permissions", exact=True).get_by_role(
            "columnheader", name="Administrator", exact=True
        )
    ).to_be_visible()

    _open(page, "configuration/approvals", "Approval rules")
    page.get_by_role("tab", name="Approvers", exact=True).click()
    expect(page.get_by_role("button", name="Add role", exact=True)).to_be_visible()
    _open(page, "configuration/buying-rules", "Buying rules")
    for tab, probe in (
        ("Supplier selection", "New version"),
        ("Touchless orders", "New version"),
        ("Forward buys", re.compile(r"^(Set rule|New version)$")),
        ("Price thresholds", re.compile(r"^(Set rule|New version)$")),
        ("Bills without a PO", None),
        ("Single-source items", "Add item"),
    ):
        control = page.get_by_role("tab", name=tab, exact=True)
        control.click()
        expect(control).to_have_attribute("aria-selected", "true")
        panel = page.get_by_role("tabpanel", name=tab, exact=True)
        expect(panel.get_by_role("heading", name=tab, exact=True)).to_be_visible()
        if probe:
            expect(panel.get_by_role("button", name=probe, exact=True)).to_be_visible()
    assert page.errors == []  # type: ignore[attr-defined]


def test_a_policy_change_needs_a_reason_is_checked_and_shows_in_the_history_and_the_audit_page(
    company: Company, browser: Any
) -> None:
    page = open_page(browser, LAPTOP)
    sign_in(page, company.emails["Admin"])
    _open(page, "configuration/policies", "Policies")
    days = _row(page, "Days suppliers get to quote")
    editor = page.locator("#configuration-editor")
    save = editor.get_by_role("button", name="Save change", exact=True)
    field = editor.locator('[name="value"]')
    reason = editor.locator('[name="reason"]')
    note = "suppliers asked for a day more"

    days.get_by_role("button", name="Change", exact=True).click()
    field.fill("7")
    save.click()
    _invalid(reason)
    reason.fill(note)
    save.click()
    expect(days).to_contain_text("7 working days")
    days.get_by_role("button", name="History", exact=True).click()
    history = page.locator("#policyHistory")
    expect(history.get_by_role("row").filter(has_text="7 working days")).to_contain_text(note)
    history.get_by_role("button", name="Close panel", exact=True).click()

    _open(page, "configuration/email", "Email")
    page.locator('[data-config-change="policy/request_mailbox"]').click()
    field.fill("not an address")
    reason.fill(note)
    save.click()
    expect(editor.get_by_text("must be an email address", exact=False)).to_be_visible()
    field.fill("Requests@Plant.example")
    save.click()
    expect(page.get_by_text("requests@plant.example", exact=True)).to_be_visible()
    page.locator('[data-policy-history="policy/request_mailbox"]').click()
    expect(history.get_by_role("row").filter(has_text="requests@plant.example")).to_contain_text(note)

    rows = _audit(page, "setup.policy")
    for key in ("request_mailbox", "default_rfq_response_days"):
        entry = rows.filter(has_text=key).first
        entry.get_by_role("button", name="Setup · Policy", exact=True).click()
        detail = page.locator("#audit-preview")
        expect(detail).to_contain_text(note)
        detail.get_by_role("button", name="Close panel", exact=True).click()
    assert page.errors == []  # type: ignore[attr-defined]


def test_a_new_touchless_version_takes_effect_and_the_old_one_stays_in_the_history(
    company: Company, browser: Any
) -> None:
    page = open_page(browser, LAPTOP)
    sign_in(page, company.emails["Admin"])
    _open(page, "configuration/buying-rules", "Buying rules")
    page.get_by_role("tab", name="Supplier selection", exact=True).click()
    page.get_by_role("tabpanel", name="Supplier selection", exact=True).get_by_role(
        "button", name="New version"
    ).click()
    editor = page.locator("#config-rule-editor")
    note = "limits reviewed with the purchase manager"
    editor.get_by_label("Reason", exact=True).fill(note)
    editor.get_by_label("Price weight (%)", exact=True).fill("50")
    save = editor.get_by_role("button", name="Save change", exact=True)
    weight_total_visible = editor.get_by_text("Weights add up to 110 of 100.", exact=True).is_visible()
    save.click()
    expect(
        editor.get_by_role("alert").filter(has_text=re.compile(r"weights must add up to 100.*110", re.I))
    ).to_be_visible()
    editor.get_by_role("button", name="Cancel", exact=True).click()
    page.get_by_role("dialog", name="Discard this change?", exact=True).get_by_role(
        "button", name="Discard", exact=True
    ).click()

    page.get_by_role("tab", name="Touchless orders", exact=True).click()
    touchless = page.get_by_role("tabpanel", name="Touchless orders", exact=True)
    expect(touchless.get_by_text(re.compile(r"(?:In force from|Since setup).*Version 1"))).to_be_visible()
    in_force = touchless.get_by_role("table", name="Rule in force", exact=True)
    expect(in_force.get_by_text("Buyer approval band", exact=False)).to_be_visible()
    touchless.get_by_role("button", name="New version", exact=True).click()
    editor.get_by_label("Order limit (₹)", exact=True).fill("50000")
    editor.get_by_label("Reason", exact=True).fill(note)
    save.click()

    expect(touchless.get_by_text(re.compile(r"In force from .*Version 2"))).to_be_visible()
    expect(in_force.get_by_role("row").filter(has_text="Order limit")).to_contain_text("₹50,000")
    expect(in_force.get_by_role("row").filter(has_text="Price tolerance")).to_contain_text(re.compile(r"2(?:\.0+)?%"))
    touchless.get_by_text("Change history", exact=True).click()
    versions = touchless.get_by_role("table", name="Rule versions", exact=True)
    expect(versions.get_by_role("row").filter(has_text="2 · In force")).to_contain_text(note)
    old = versions.get_by_role("row").filter(
        has=page.get_by_role("cell", name=re.compile(r"^1 · (Earlier|Superseded)$"))
    )
    expect(old).to_contain_text("Set up with the company")
    expect(old).not_to_contain_text("In force")
    with Session(routing.engine_for(company.slug)) as s:
        assert s.execute(text("select count(*) from touchless_rule")).scalar_one() == 2
        assert s.execute(text("select value_limit from touchless_rule where version = 2")).scalar_one() == Decimal(
            "50000.00"
        )
        assert (
            s.execute(
                text("select count(*) from audit_event where action = 'touchless_rule.change' and reason = :r"),
                {"r": note},
            ).scalar_one()
            == 1
        )
    assert page.errors == []  # type: ignore[attr-defined]
    assert weight_total_visible, "Product gap: the supplier selection editor should show the live total of the weights."


def test_a_person_is_added_from_company_setup_with_a_reason(company: Company, browser: Any) -> None:
    page = open_page(browser, LAPTOP)
    sign_in(page, company.emails["Admin"])
    _open(page, "configuration/people-roles", "Users and roles")
    page.get_by_role("button", name="Add person", exact=True).click()
    editor = page.locator("#configuration-editor")
    editor.get_by_label("Work email", exact=True).fill(f"new{uuid.uuid4().hex[:5]}@example.com")
    editor.get_by_label("Full name", exact=True).fill("New Joiner")

    add = editor.get_by_role("button", name="Send invite", exact=True)
    reason = editor.locator('[name="reason"]')
    add.click()
    _invalid(reason)
    reason.fill("new store assistant joined")
    add.click()

    expect(_row(page, "New Joiner")).to_contain_text("Invited")
    page.get_by_role("combobox", name="Person", exact=True).select_option(label="New Joiner")
    expect(page.get_by_role("cell", name="new store assistant joined", exact=True)).to_be_visible()


def test_automation_controls_set_a_level_with_a_reason_and_the_locked_ones_stay_with_a_person(
    company: Company, browser: Any
) -> None:
    page = open_page(browser, LAPTOP)
    sign_in(page, company.emails["Admin"])
    _open(page, "configuration/automation", "Automation")
    levels_summary = page.get_by_text("Decision levels, AI capabilities and usage", exact=True)
    levels_summary.click()
    levels = page.get_by_role("table", name="Decision levels", exact=True)
    expect(levels.get_by_text("Person only", exact=True)).to_have_count(6)
    for locked in (
        "Approve a payment run",
        "Activate or block a supplier",
        "Release a payment block on an invoice",
        "Send a request for quotation",
        "Enter an invoice read from a document",
        "Confirm a stock check without a person",
    ):
        row = levels.get_by_role("row").filter(has_text=locked)
        expect(row.get_by_text("Person only", exact=True)).to_be_visible()
        expect(row.get_by_role("combobox")).to_have_count(0)
        expect(row.locator("[data-automation-change]")).to_have_count(0)

    quote = levels.get_by_role("row").filter(has_text="Accept a quote read from an email")
    # a table row has the one soft Action button (its history is in its panel)
    quote.get_by_role("button", name=re.compile(r"^Change")).click()
    editor = page.locator("#automation-editor")
    level = editor.get_by_role("combobox", name="Level", exact=True)
    level.select_option("off")
    save = editor.get_by_role("button", name="Save change", exact=True)
    reason = editor.locator('[name="reason"]')
    save.click()
    _invalid(reason)
    reason.fill("a person checks every quote for now")
    save.click()
    expect(editor).to_be_hidden()
    page.reload()
    levels_summary.click()
    quote.get_by_role("button", name=re.compile(r"^Change")).click()
    expect(level).to_have_value("off")

    token = create_access_token(company.ids["Admin"], company.slug, "Admin")
    asked = httpx.put(
        f"{URL}/api/setup/automation/payment_run.approve",
        json={"level": "auto", "min_confidence": "0.9", "max_wrong_rate": "0.02", "reason": "try"},
        headers={"Authorization": f"Bearer {token}"},
    )
    assert asked.status_code == 422 and "can never be set to act alone" in asked.json()["detail"]
    assert page.errors == []  # type: ignore[attr-defined]
    editor.get_by_role("button", name="Close panel", exact=True).click()
    expect(
        levels.get_by_role("row").filter(has_text="Confirm a stock check without a person"),
        "Product gap: the locked stock check should explain that a storekeeper confirms every check in Phase 1.",
    ).to_contain_text("a storekeeper confirms every stock check in Phase 1")


def test_the_kill_switch_stops_everything_and_switches_back(company: Company, browser: Any) -> None:
    page = open_page(browser, LAPTOP)
    sign_in(page, company.emails["Admin"])
    _open(page, "configuration/automation", "Automation")
    editor = page.locator("#automation-editor")
    stop = page.get_by_role("button", name="Stop automation", exact=True)
    resume = page.get_by_role("button", name="Resume automation", exact=True)
    expect(stop).to_be_visible()
    expect(page.get_by_text("Ready", exact=True).first).to_be_visible()
    stop.click()
    expect(editor).to_contain_text("Automatic actions stop at once")
    editor.get_by_label("Reason", exact=True).fill("checking the supplier agent")
    editor.get_by_role("button", name="Stop automation", exact=True).click()
    expect(editor).to_be_hidden()
    expect(resume).to_be_visible()
    expect(page.get_by_text("Stopped", exact=True).first).to_be_visible()
    expect(page.get_by_text("checking the supplier agent", exact=False)).to_be_visible()

    resume.click()
    restart = editor.get_by_role("button", name="Resume automation", exact=True)
    restart.click()
    reason = editor.locator('[name="reason"]')
    _invalid(reason)
    reason.fill("check finished")
    restart.click()
    expect(editor).to_be_hidden()
    expect(stop).to_be_visible()
    page.reload()
    expect(stop).to_be_visible()
    expect(page.get_by_text("Ready", exact=True).first).to_be_visible()


def test_a_person_who_opens_a_page_of_another_role_gets_a_plain_message_and_no_failed_request(
    company: Company, browser: Any
) -> None:
    page = open_page(browser, LAPTOP)
    refused: list[str] = []
    page.on("response", lambda r: refused.append(r.url) if r.status == 403 else None)
    sign_in(page, company.emails["Requester"])
    for path in (
        "audit-jobs/audit",
        "audit-jobs/agent-runs",
        "configuration/approvals",
        "configuration/people-roles",
        "approvals/decisions",
    ):
        page.goto(f"{URL}/#/{path}")
        expect(page.get_by_text("You do not have access to this work area", exact=True)).to_be_visible()
        expect(page.get_by_text("Ask your administrator if you need access.", exact=True)).to_be_visible()
    assert refused == []


def test_a_person_who_is_not_the_admin_sees_neither_page(company: Company, browser: Any) -> None:
    for role in ("Requester", "Buyer", "Finance"):
        page = open_page(browser, LAPTOP)
        sign_in(page, company.emails[role])
        for path, action in (("people-roles", "Add person"), ("automation", "Stop automation")):
            expect(page.locator(f'#navGroups a[href="#/configuration/{path}"]')).to_have_count(0)
            page.goto(f"{URL}/#/configuration/{path}")
            expect(page.get_by_text("You do not have access to this work area", exact=True)).to_be_visible()
            expect(page.get_by_role("button", name=action, exact=True)).to_have_count(0)

        token = create_access_token(company.ids[role], company.slug, role)
        for path in ("/api/setup/people", "/api/setup/policies", "/api/setup/automation"):
            refused = httpx.get(f"{URL}{path}", headers={"Authorization": f"Bearer {token}"})
            assert refused.status_code == 403, (role, path)
