"""Browser tests of the development super admin's switcher in both apps (platform/dev_switch.py; development only).

Given the switch is on, when the super admin signs in for the first time it chooses a company and a user, and from then
on the top bar switches to another user at once; the app is then exactly that user's.
"""

import os
import secrets
import shutil
import tempfile
import uuid
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from playwright.sync_api import Page, expect
from test_web_shell import ADMIN, LAPTOP, URL, Company, browser, company, open_page, server  # noqa: F401 - fixtures

from p2p.config import get_settings

EMAIL = f"sa{uuid.uuid4().hex[:6]}@p2p.example"
PASSWORD = secrets.token_urlsafe(16)  # made up for the run: never written anywhere
STATE = Path(tempfile.mkdtemp(prefix="p2p-dev-switch-"))


@pytest.fixture(scope="module", autouse=True)
def switched_on() -> Iterator[None]:
    """Set before the module's server starts, which reads them from the environment."""
    values = {
        "DEV_SUPERADMIN": "true",
        "SUPERADMIN_EMAIL": EMAIL,
        "SUPERADMIN_PASSWORD": PASSWORD,
        "STORAGE_DIR": str(STATE),
    }
    before = {k: os.environ.get(k) for k in values}
    os.environ.update(values)
    get_settings.cache_clear()
    yield
    for key, value in before.items():
        if value is None:
            os.environ.pop(key, None)
        else:
            os.environ[key] = value
    get_settings.cache_clear()
    shutil.rmtree(STATE, ignore_errors=True)


def _forget_last_user() -> None:
    (STATE / "dev-superadmin.json").unlink(missing_ok=True)


def test_the_main_app_asks_for_a_company_and_user_first_then_switches_from_the_top_bar(
    company: Company, browser: Any
) -> None:
    _forget_last_user()
    page = open_page(browser, LAPTOP)
    page.goto(f"{URL}/")
    page.locator("#loginEmail").fill(EMAIL)
    page.locator("#loginPassword").fill(PASSWORD)
    page.locator("#loginButton").click()

    expect(page.get_by_role("heading", name="Choose a company and a user")).to_be_visible()
    page.locator("#devCompany").select_option(company.slug)
    expect(page.locator("#devUser option", has_text="Buyer Person — Buyer")).to_have_count(1)
    page.locator("#devUser").select_option(label="Buyer Person — Buyer")
    page.get_by_role("button", name="Open as this user").click()

    expect(page.locator(".user-badge .who")).to_have_text("Buyer Person")
    expect(page.locator(".user-badge .role")).to_have_text("Buyer")
    expect(page.locator("#navList").get_by_role("link", name="Emails")).to_be_visible()
    expect(page.locator(".dev-switch #devUser")).to_have_value(str(company.ids["Buyer"]))

    page.locator(".dev-switch #devUser").select_option(label="Approver Person — Approver")
    expect(page.locator(".user-badge .who")).to_have_text("Approver Person")
    page.goto(f"{URL}/#/emails")
    expect(page.get_by_role("heading", name="Emails")).to_be_visible()
    assert page.errors == []  # type: ignore[attr-defined]


def test_the_admin_app_asks_for_a_company_and_user_first_then_switches_from_the_top_bar(
    company: Company, browser: Any
) -> None:
    _forget_last_user()
    page = open_page(browser, LAPTOP)
    page.goto(f"{ADMIN}/login")
    page.get_by_label("Email").fill(EMAIL)
    page.get_by_label("Password").fill(PASSWORD)
    page.get_by_role("button", name="Sign in").click()

    expect(page.get_by_role("heading", name="Choose a company and a user")).to_be_visible()
    page.get_by_label("Switch company").select_option(company.slug)
    page.get_by_label("Switch user").select_option(label="Admin Person — Admin")
    page.get_by_role("button", name="Open as this user").click()
    page.wait_for_url(f"{ADMIN}/")
    expect(page.get_by_text("Welcome, Admin Person")).to_be_visible()

    page.get_by_label("Switch user").select_option(label="Requester Person — Requester")
    expect(page.get_by_text("Welcome, Requester Person")).to_be_visible()
    expect(page.get_by_label("Main").get_by_role("link")).to_have_text(["Home"])  # exactly the requester's menu
    assert page.errors == []  # type: ignore[attr-defined]


def test_the_next_sign_in_opens_as_the_last_user(company: Company, browser: Any) -> None:
    page: Page = open_page(browser, LAPTOP)
    page.goto(f"{URL}/")
    page.locator("#loginEmail").fill(EMAIL)
    page.locator("#loginPassword").fill(PASSWORD)
    page.locator("#loginButton").click()

    expect(page.locator(".user-badge .who")).to_have_text("Requester Person")  # where the last test left it
