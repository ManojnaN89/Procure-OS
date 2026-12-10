"""A Veridian buyer's sent sugar order goes through receipt and quality in the browser."""

import re
import uuid
from datetime import timedelta
from decimal import Decimal
from subprocess import Popen
from typing import Any

from playwright.sync_api import Page, Response, expect
from test_main_ui import open_app, record_rows, sign_in
from test_web_shell import LAPTOP, URL, browser, server  # noqa: F401 - fixtures

from p2p.platform import demo, mail, routing, tenants
from p2p.platform.demo_cases_veridian import _Run, _sugar


def _post(page: Page, endpoint: str, selector: str) -> Response:
    with page.expect_response(lambda r: r.request.method == "POST" and r.url.endswith(endpoint)) as posted:
        page.locator(selector).click()
    response = posted.value
    assert response.ok, (endpoint, response.status, response.text())
    return response


def test_veridian_store_and_quality_release_a_sugar_lot(
    control_db: str, server: Popen[bytes], browser: Any, monkeypatch: Any
) -> None:
    slug = f"vb{uuid.uuid4().hex[:8]}"
    monkeypatch.setattr(mail, "send_email", lambda to, subject, body, **kw: str(kw.get("message_id")))
    try:
        demo.reset_company(demo.company("veridian"), credentials=None, slug=slug)
        run = _Run(slug)
        try:
            po = _sugar(run)
            today = run.today
            batch = "SUG-BROWSER-01"

            def actor(role: str, route: str) -> Page:
                page = open_app(browser, LAPTOP)
                sign_in(page, f"{role}@veridian.example", demo.DEV_PASSWORD)
                page.goto(f"{URL}/#/{route}")
                return page

            store = actor("store", "receiving")
            row = store.locator("#waitingWrap").get_by_role("row").filter(has_text=po)
            row.get_by_role(
                "link", name="Receive", exact=True
            ).click()  # the row's one next step: the order's receive page, a full page
            card = store.locator("[data-receive-entry]")
            card.get_by_label(re.compile(r"^Received now:")).fill("1000")
            card.get_by_label("Batch number", exact=True).fill(batch)
            card.get_by_label("Manufactured on", exact=True).fill((today - timedelta(days=1)).isoformat())
            card.get_by_label("Expiry date", exact=True).fill((today + timedelta(days=120)).isoformat())
            card.get_by_role("tab", name="Delivery details", exact=True).click()  # the references are on their own tab
            card.get_by_label("Delivery challan", exact=True).fill("DEMO-BROWSER-01")
            card.locator("#recvPost").click()  # its label carries the totals
            confirm = "dialog.suite-confirm .btn-primary"
            receipt = _post(store, f"/api/purchase-orders/{po}/receive", confirm).json()["receipt"]
            expect(store.locator("#toastHost")).to_contain_text("Waiting for quality inspection")
            expect(store.locator(".rec-std-head").get_by_text(receipt, exact=True)).to_be_visible()
            expect(store.locator("#appContent")).to_contain_text(po)  # the receipt names its order
            expect(store.locator("#inspectNow")).to_have_count(0)  # the receiver is not offered Inspect
            lot = run.lot_of(batch)
            assert run.q("select status, certificate_verified_at from stock_lot where id=:i", i=lot) == [
                ("quarantine", None)
            ]

            analyst = actor("quality", "inventory")
            analyst.get_by_role("tab", name=re.compile(r"^Batches\b")).click()
            analyst_row = record_rows(analyst, "Batches").filter(has_text=batch)
            analyst_row.get_by_role("button", name="Attach", exact=True).click()
            analyst.get_by_label("Certificate file (required)").set_input_files(
                {"name": "DEMO-COA.pdf", "mimeType": "application/pdf", "buffer": b"%PDF-1.4\n% synthetic COA\n"}
            )
            analyst.get_by_label("Certificate number", exact=True).fill(f"COA-{batch}")
            path = f"/api/inventory/batches/{lot}/certificate"
            _post(analyst, path, "#coaSave")
            expect(analyst_row).to_contain_text("Not verified")

            qa = actor("qa", "inventory")
            qa.get_by_role("tab", name=re.compile(r"^Batches\b")).click()
            qa_row = record_rows(qa, "Batches").filter(has_text=batch)
            qa_row.get_by_role("button", name="Verify", exact=True).click()
            _post(qa, f"{path}/verify", "#coaVerify")
            expect(qa_row.get_by_text("Verified", exact=True)).to_be_visible()
            qa.goto(f"{URL}/#/receiving/{receipt}")
            qa.get_by_role("link", name="Inspect", exact=True).click()
            qa.get_by_label(re.compile(r"^Accepted:")).fill("1000")
            qa.get_by_role("button", name="Confirm inspection", exact=True).click()
            _post(qa, f"/api/receipts/{receipt}/inspect", confirm)
            expect(qa.locator("#appContent .rec-std-status")).to_have_text("Accepted")
            expect(qa.locator("#toastHost")).to_contain_text("Accepted goods released to stock")
            assert run.q("select status, certificate_verified_at is not null from stock_lot where id=:i", i=lot) == [
                ("released", True)
            ]
            assert run.q("select qty_accepted from gr_line where gr_no=:n", n=receipt) == [(Decimal("1000"),)]
        finally:
            run.db.close()
    finally:
        routing.clear_engine_cache()
        tenants.drop_tenant(slug)
