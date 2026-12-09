"""Veridian sugar: AP enters an invoice, Finance plans and files, and CFO approves with a mailed code."""

import csv
import hashlib
import re
import socket
import threading
import time
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from decimal import Decimal
from pathlib import Path
from typing import Any

import httpx
import pytest
import uvicorn
from playwright.sync_api import Browser, Page, expect
from test_main_ui import LAPTOP, open_app, sign_in
from test_web_shell import browser  # noqa: F401 - fixture

from p2p.config import get_settings
from p2p.formulas.calendar import pin_today
from p2p.main import app
from p2p.platform import demo, mail, reference, routing, tenants, users
from p2p.platform.demo_cases_veridian import _receipt, _Run, _sugar


@contextmanager
def _local_app() -> Iterator[str]:
    # Bind before starting the thread, so only this test can claim the OS-assigned port.
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        base_url = f"http://127.0.0.1:{listener.getsockname()[1]}"
        server = uvicorn.Server(uvicorn.Config(app, log_level="warning", timeout_graceful_shutdown=5))
        thread = threading.Thread(target=server.run, kwargs={"sockets": [listener]}, daemon=True)
        thread.start()
        try:
            deadline = time.monotonic() + 30
            while thread.is_alive() and time.monotonic() < deadline:
                try:
                    response = httpx.get(f"{base_url}/api/health", timeout=1, trust_env=False)
                    assert response.is_success and response.json()["database"] == "ok", response.text
                    break
                except httpx.TransportError:
                    time.sleep(0.1)
            else:
                pytest.fail("the scratch Veridian app did not start")
            yield base_url
        finally:
            server.should_exit = True
            thread.join(timeout=10)
            assert not thread.is_alive(), "the scratch Veridian app did not stop"


@pytest.fixture
def veridian_sugar(
    control_db: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> Iterator[tuple[_Run, str, list[tuple[str, str, str]]]]:
    slug = f"vbank{uuid.uuid4().hex[:8]}"
    outbox: list[tuple[str, str, str]] = []

    def capture(to: str, subject: str, body: str, **kwargs: object) -> str:
        outbox.append((to, subject, body))
        return str(kwargs.get("message_id") or mail.new_message_id())

    monkeypatch.setattr(mail, "send_email", capture)
    monkeypatch.setenv("STORAGE_DIR", str(tmp_path / "storage"))
    get_settings.cache_clear()
    try:
        demo.reset_company(demo.company("veridian"), dataset=tmp_path / "dataset", credentials=None, slug=slug)
        run = _Run(slug)
        try:
            po = _sugar(run)
            _receipt(run, po, 1000, "SUG-BROWSER-0001")
            yield run, po, outbox
        finally:
            run.client.close()
            run.db.close()
    finally:
        routing.clear_engine_cache()
        tenants.drop_tenant(slug)
        get_settings.cache_clear()


@contextmanager
def _signed_in(chromium: Browser, base_url: str, role: str) -> Iterator[Page]:
    page = open_app(chromium, LAPTOP, base_url=base_url)
    try:
        sign_in(page, f"{role}@veridian.example", demo.DEV_PASSWORD, base_url=base_url)
        yield page
    finally:
        page.context.close()


def _post(page: Page, button: str, path: str) -> dict[str, Any]:
    with page.expect_response(lambda r: r.url.endswith(path) and r.request.method == "POST") as posted:
        page.locator(button).click()
    response = posted.value
    assert response.ok, f"{path}: {response.status} {response.text()}"
    return response.json()


def _enter_sugar_invoice(ap: Page, run: _Run, po: str) -> str:
    ((supplier, needs_irn),) = run.q(
        "select s.code, s.e_invoice_applicable from supplier s join po p on p.supplier_code = s.code where p.no = :p",
        p=po,
    )
    number = "VER-SUGAR-BROWSER-01"
    ap.goto("#/invoices")
    ap.get_by_role("link", name="Enter manually", exact=True).click()
    ap.locator("#invSupplierPick").fill(supplier)  # the supplier is a type-ahead picker over the hidden select
    ap.locator("#invOrder").select_option(po)
    ap.get_by_label("Supplier's invoice number", exact=True).fill(number)
    ap.get_by_label("Invoice date", exact=True).fill(run.day())
    if needs_irn:
        ap.locator("#invIrn").fill(hashlib.sha256(f"{supplier}|{number}".encode()).hexdigest().upper())
    line = ap.locator(f'#invLines tr[data-po="{po}"][data-line="1"]')
    expect(line).to_contain_text("RM-SUGAR")
    line.get_by_label(re.compile(r"^Quantity for")).fill("1000")
    line.get_by_label(re.compile(r"^Price for")).fill("46.00")
    invoice = str(_post(ap, "#invSave", "/api/invoices")["invoice"])
    expect(ap.locator("#appContent")).to_contain_text(number)
    expect(ap.locator(".rec-std-head").get_by_text("Approved for payment", exact=True)).to_be_visible()
    expect(ap.get_by_text("₹48,300.00", exact=True).filter(visible=True).first).to_be_visible()
    assert run.q(
        "select i.status, i.total, l.po_no, l.qty, l.unit_price "
        "from invoice i join invoice_line l on l.invoice_no = i.no where i.no = :i",
        i=invoice,
    ) == [("approved", Decimal("48300.00"), po, Decimal("1000"), Decimal("46.00"))]
    return invoice


def _approve_run(cfo: Page, run_no: str, outbox: list[tuple[str, str, str]]) -> None:
    cfo.goto(f"#/payments/{run_no}")
    code = cfo.get_by_label("One-time code from your email", exact=True)
    expect(code).to_be_visible()
    cfo.get_by_role("button", name="Approve run", exact=True).click()
    expect(cfo.locator("#runNote")).to_have_text("Enter the one-time code from your email.")
    _post(cfo, "#sendCode", f"/api/payment-runs/{run_no}/code")
    (body,) = [
        body
        for to, subject, body in outbox
        if to == "cfo@veridian.example" and subject == f"Your code to approve payment run {run_no}"
    ]
    match = re.search(r"Your one-time code is (\d{6})\.", body)
    assert match is not None, "the approval email did not contain a six-digit code"
    code.fill(match[1])
    result = _post(cfo, "#approveRun", f"/api/payment-runs/{run_no}/approve")
    assert result["status"] == "approved"
    expect(cfo.locator("#toastHost")).to_contain_text("Ready for Finance to prepare the bank file")
    expect(code).to_have_count(0)


def test_veridian_sugar_invoice_is_paid_only_after_the_bank_statement(
    browser: Browser, veridian_sugar: tuple[_Run, str, list[tuple[str, str, str]]]
) -> None:
    run, po, outbox = veridian_sugar
    with _local_app() as base_url:
        with _signed_in(browser, base_url, "ap") as ap:
            invoice = _enter_sugar_invoice(ap, run, po)

        with _signed_in(browser, base_url, "finance") as finance:
            calendar = reference.calendar_for(run.db)
            day = run.today if calendar.is_working_day(run.today) else calendar.next_working_day(run.today)
            finance.goto("#/payments?view=to-pay")
            due = (
                finance.get_by_role("table", name="Invoices to pay", exact=True)
                .get_by_role("row")
                .filter(has_text=invoice)
            )
            expect(due.get_by_text(invoice, exact=True)).to_be_visible()
            due.get_by_role("checkbox").check()
            finance.get_by_role("button", name="Propose run", exact=True).click()
            with finance.expect_response(
                lambda r: r.url.endswith("/api/payment-runs") and r.request.method == "POST"
            ) as posted:
                finance.locator(".suite-confirm").get_by_role("button", name="Propose run", exact=True).click()
            assert posted.value.ok, posted.value.text()
            run_no = str(posted.value.json()["run"])
            expect(finance.locator(".rec-std-head h1")).to_contain_text("Payment run")
            expect(finance.locator(".rec-std-head").get_by_text(run_no, exact=True)).to_be_visible()
            expect(finance.locator("#approveRun")).to_have_count(0)
            expect(finance.locator("#makeFile")).to_have_count(0)

            with _signed_in(browser, base_url, "cfo") as cfo:
                _approve_run(cfo, run_no, outbox)

            finance.reload()
            _post(finance, "#makeFile", f"/api/payment-runs/{run_no}/file")
            payments = finance.get_by_role("table", name="Payments in this run", exact=True)
            expect(payments.get_by_role("cell", name="In the bank file", exact=True)).to_be_visible()
            with finance.expect_download() as downloaded:
                finance.get_by_role("button", name="Download bank file", exact=True).click()
            assert downloaded.value.suggested_filename == f"{run_no}-bank-file.csv"
            with downloaded.value.path().open(encoding="utf-8", newline="") as file:
                (instruction,) = list(csv.DictReader(file))

            ((pay_no, amount, payment_status, invoice_status),) = run.q(
                "select p.no, p.amount, p.status, i.status from payment p "
                "join payment_allocation a on a.payment_no = p.no join invoice i on i.no = a.invoice_no "
                "where p.run_no = :r and i.no = :i",
                r=run_no,
                i=invoice,
            )
            assert (payment_status, invoice_status) == ("in_file", "approved")
            assert instruction["payment_no"] == pay_no
            assert Decimal(instruction["amount"]) == amount > 0

            # The downloaded instruction never leaves this test. Simulate the bank's debit on the run date.
            utr = "SYNTHVERIDIAN0001"
            pin_today(day)
            finance.get_by_label("Bank statement CSV", exact=True).set_input_files(
                {
                    "name": "synthetic-veridian-statement.csv",
                    "mimeType": "text/csv",
                    "buffer": f"date,utr,narration,debit,credit\n{day},{utr},NEFT {pay_no} TEST,{amount},0.00\n".encode(),
                }
            )
            result = _post(finance, "#importStmt", "/api/payment-runs/statement")
            assert [line["payment"] for line in result["settled"]] == [pay_no]
            assert result["runs_paid"] == [run_no]
            assert result["for_a_person"] == []
            expect(payments.get_by_role("cell", name="Settled by the bank", exact=True)).to_be_visible()

    assert run.q(
        "select r.status, p.status, i.status, b.status, b.direction, b.utr, b.amount "
        "from payment_run r join payment p on p.run_no = r.no join payment_allocation a on a.payment_no = p.no "
        "join invoice i on i.no = a.invoice_no join bank_statement_line b on b.id = p.settled_line_id "
        "and b.payment_no = p.no where r.no = :r and i.no = :i",
        r=run_no,
        i=invoice,
    ) == [("paid", "settled", "paid", "matched", "debit", utr, amount)]
    assert run.q(
        "select o.status from payment_run_approval s join one_time_code o on o.id = s.code_id where s.run_no = :r",
        r=run_no,
    ) == [("used",)]
    actions = dict(
        run.q(
            "select action, actor_id from audit_event where entity_id in (:i, :r, :p) and action in "
            "('invoice.enter', 'payment_run.propose', 'payment_run.approve', 'payment_run.file', 'payment.settle')",
            i=invoice,
            r=run_no,
            p=pay_no,
        )
    )
    actor = {
        role: str(users.user_id_by_email(run.slug, f"{role}@veridian.example")) for role in ("ap", "finance", "cfo")
    }
    assert actions == {
        "invoice.enter": actor["ap"],
        "payment_run.propose": actor["finance"],
        "payment_run.approve": actor["cfo"],
        "payment_run.file": actor["finance"],
        "payment.settle": actor["finance"],
    }
