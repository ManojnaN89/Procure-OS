"""A Veridian buyer's sent sugar order goes through receipt and quality in the browser."""

import uuid
from datetime import timedelta
from decimal import Decimal
from subprocess import Popen
from typing import Any

from playwright.sync_api import Page, Response, expect
from test_main_ui import open_app, sign_in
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
            card = store.locator("#waitingWrap .panel", has_text=po)
            card.locator(".recv-open").click()
            card.locator(".recv-qty").fill("1000")
            card.locator(".recv-challan").fill("DEMO-BROWSER-01")
            card.locator(".recv-batch").fill(batch)
            card.locator(".recv-mfg").fill((today - timedelta(days=1)).isoformat())
            card.locator(".recv-expiry").fill((today + timedelta(days=120)).isoformat())
            card.locator(".recv-send").click()
            receipt = _post(store, f"/api/purchase-orders/{po}/receive", "#recvPost").json()["receipt"]
            expect(store.get_by_role("heading", name=f"{receipt} · {po}", exact=True)).to_be_visible()
            expect(store.locator("#inspectBtn")).to_have_count(0)
            lot = run.lot_of(batch)
            assert run.q("select status, certificate_verified_at from stock_lot where id=:i", i=lot) == [
                ("quarantine", None)
            ]

            analyst = actor("quality", "inventory")
            analyst.get_by_role("tab", name="Batches").click()
            row = f'tr[data-lot="{lot}"]'
            analyst.locator(f'{row} [data-coa="attach"]').click()
            analyst.locator("#coaFile").set_input_files(
                {"name": "DEMO-COA.pdf", "mimeType": "application/pdf", "buffer": b"%PDF-1.4\n% synthetic COA\n"}
            )
            analyst.locator("#coaNumber").fill(f"COA-{batch}")
            path = f"/api/inventory/batches/{lot}/certificate"
            _post(analyst, path, "#coaSave")
            expect(analyst.locator(row)).to_contain_text("Not verified")

            qa = actor("qa", "inventory")
            qa.get_by_role("tab", name="Batches").click()
            qa.locator(f'{row} [data-coa="verify"]').click()
            _post(qa, f"{path}/verify", "#coaVerify")
            expect(qa.locator(row).get_by_text("Verified", exact=True)).to_be_visible()
            qa.goto(f"{URL}/#/receiving/{receipt}")
            qa.locator(".insp-acc").fill("1000")
            _post(qa, f"/api/receipts/{receipt}/inspect", "#inspectBtn")
            expect(qa.locator("#appContent")).to_contain_text("Inspection passed")
            assert run.q("select status, certificate_verified_at is not null from stock_lot where id=:i", i=lot) == [
                ("released", True)
            ]
            assert run.q("select qty_accepted from gr_line where gr_no=:n", n=receipt) == [(Decimal("1000"),)]
        finally:
            run.db.close()
    finally:
        routing.clear_engine_cache()
        tenants.drop_tenant(slug)
