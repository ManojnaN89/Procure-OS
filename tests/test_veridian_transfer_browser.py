"""Veridian Stock → Transfer, from a real verified receipt lot to the Tumakuru co-packer.

From backend/, run: python -m pytest -q ../tests/test_veridian_transfer_browser.py
"""

import re
from collections.abc import Iterator
from datetime import timedelta
from decimal import Decimal

import pytest
from playwright.sync_api import Browser, expect
from sqlalchemy import text
from test_demo_veridian import Filled, filled, one  # noqa: F401 - fixture
from test_main_ui import open_app, record_rows, sign_in
from test_web_shell import LAPTOP, URL, browser, server, shot  # noqa: F401 - fixtures

from p2p.formulas.calendar import business_today, pin_today, today_is_pinned
from p2p.platform import demo, permissions, users
from p2p.platform.demo_cases_veridian import STAGES

D = Decimal
ITEM = "RM-SUGAR"
SOURCE = "PLT-BLR"
DESTINATION = "COP-TMK"
STORE = "store@veridian.example"
QUANTITY = D("37.125")
UNIT_COST = D("46.00")
LOT_DETAILS = (
    "batch_no, mfg_date, expiry_date, status, released_by, released_at, "
    "certificate_no, certificate_document_id, certificate_verified_by, certificate_verified_at"
)


@pytest.fixture(scope="module", autouse=True)
def _seed_day() -> Iterator[None]:
    previous = business_today() if today_is_pinned() else None
    pin_today(
        business_today()
    )  # the company is made on the real day and its lots are dated from it; the server follows
    try:
        yield
    finally:
        pin_today(previous)


def _balances(company: Filled) -> dict[str, Decimal]:
    company.db.rollback()
    result = {SOURCE: D(0), DESTINATION: D(0)}
    rows = company.db.execute(
        text("select location_code, on_hand from stock_level where item_code = :i and location_code in (:s, :d)"),
        {"i": ITEM, "s": SOURCE, "d": DESTINATION},
    )
    for location, on_hand in rows:
        result[location] = on_hand
    return result


def test_store_transfers_a_verified_veridian_batch_to_tumakuru(
    filled: Filled, browser: Browser, server: object
) -> None:
    assert filled.result.stopped is None, filled.result.stopped
    receipt, batch = filled.result.cases[STAGES[2]].split(", ")
    storekeeper = users.user_id_by_email(filled.slug, STORE)
    assert storekeeper is not None
    for location in (SOURCE, DESTINATION):
        assert permissions.can(filled.db, storekeeper, "stock.issue", location=location)
    source_lot, lot_before, *trace = one(
        filled,
        f"select lot_id, on_hand, {LOT_DETAILS} from stock_batch_level "
        "where item_code = :i and location_code = :s and gr_no = :gr and batch_no = :b",
        i=ITEM,
        s=SOURCE,
        gr=receipt,
        b=batch,
    )
    assert lot_before == D(1000)
    made_on = filled.result.day  # the day populate ran: received 5 days after manufacture, expiry at 365 - 5 days
    assert made_on is not None
    assert trace[:4] == [batch, made_on - timedelta(days=5), made_on + timedelta(days=360), "released"]
    assert trace[6] == f"COA-{batch}" and all(trace[7:])  # stored document and verification evidence
    assert one(
        filled,
        "select qty, unit_cost from stock_movement where lot_id = :lot and ref_doc = :gr "
        "and type = 'requalify' and quality = 'usable'",
        lot=source_lot,
        gr=receipt,
    ) == (D(1000), UNIT_COST)
    before = _balances(filled)
    assert before == {SOURCE: D(2200), DESTINATION: D(0)}  # 700 on the shelf, the 1,000 plan lot, the 500 ERP lot

    page = open_app(browser, LAPTOP)
    try:
        sign_in(page, STORE, demo.DEV_PASSWORD)
        # one place on the list shows no Place column, so the place is chosen in the address, not read from a cell
        page.goto(f"{URL}/#/inventory?location={SOURCE}")
        expect(page.get_by_role("heading", name="Inventory", level=1)).to_be_visible()
        stock = record_rows(page, "Stock by place").filter(has_text=ITEM)
        expect(stock).to_have_count(1)
        stock.locator('[data-column="item"] button').click()
        expect(page.locator("#stock-preview")).to_contain_text("Biscuit plant, Bengaluru")  # the place of PLT-BLR
        page.locator("#stock-preview").get_by_role("button", name="Transfer", exact=True).click()
        form = page.locator("#transferForm")
        form.get_by_label("Destination").select_option(DESTINATION)
        form.get_by_label("Quantity (kg)").fill(str(QUANTITY))
        with page.expect_response(
            lambda response: response.url.endswith("/api/inventory/transfers") and response.request.method == "POST"
        ) as posted:
            page.get_by_role("button", name="Post transfer", exact=True).click()
        response = posted.value
        assert response.status == 201, response.text()
        json = response.json()
        ref, pick = json["reference"], json["lines"]
        assert json["qty"] == str(QUANTITY) and len(pick) == 1
        assert (pick[0]["source_lot_id"], pick[0]["batch_no"], pick[0]["certificate_document_id"]) == (
            source_lot,
            batch,
            trace[7],
        )
        expect(page.locator("#stockAction")).to_contain_text("Stock transferred")
        expect(page.locator("#stockAction")).to_contain_text(ref)
        expect(page.locator("#toastHost")).to_contain_text("Stock moved to Co-packer store, Tumakuru")

        page.get_by_text("Filters", exact=True).click()
        page.get_by_role("form", name="Stock filters").locator("#invLocation").select_option(DESTINATION)
        expect(stock).to_have_count(1)
        expect(stock).to_contain_text(f"{QUANTITY} kg")
        page.get_by_role("tab", name=re.compile(r"^Batches\b")).click()
        destination_batch = record_rows(page, "Batches").filter(has=page.get_by_role("button", name=batch, exact=True))
        expect(destination_batch).to_be_visible()
        destination_batch.get_by_role("button", name=batch, exact=True).click()
        batch_panel = page.locator("#stock-batch-preview")
        for detail in (ref, f"{QUANTITY} kg", f"COA-{batch}", "Verified"):
            expect(batch_panel).to_contain_text(detail)
        with page.expect_download() as coa:
            batch_panel.get_by_role("button", name="Download certificate", exact=True).click()
        assert coa.value.path().read_bytes() == f"%PDF-1.4\n% synthetic certificate of analysis for {batch}\n".encode()
        batch_provenance = batch_panel.inner_text()
        shot(page, "veridian-transfer-tumakuru")
    finally:
        page.context.close()

    assert _balances(filled) == {SOURCE: before[SOURCE] - QUANTITY, DESTINATION: before[DESTINATION] + QUANTITY}
    destination_lot = pick[0]["destination_lot_id"]
    assert one(
        filled,
        f"select b.on_hand, {LOT_DETAILS} from stock_batch_level b where b.lot_id = :lot",
        lot=source_lot,
    ) == (D(1000) - QUANTITY, *trace)
    assert one(filled, "select source_lot_id from stock_lot where id = :lot", lot=destination_lot) == (source_lot,)
    assert one(
        filled,
        f"select location_code, on_hand, {LOT_DETAILS} from stock_batch_level where lot_id = :lot",
        lot=destination_lot,
    ) == (DESTINATION, QUANTITY, *trace)
    posted_moves = filled.db.execute(
        text(
            "select type, item_code, location_code, qty, unit_cost, lot_id, quality, source from stock_movement "
            "where ref_doc = :ref order by type"
        ),
        {"ref": ref},
    ).all()
    assert posted_moves == [
        ("transfer_in", ITEM, DESTINATION, QUANTITY, UNIT_COST, destination_lot, "usable", "platform"),
        ("transfer_out", ITEM, SOURCE, QUANTITY, UNIT_COST, source_lot, "usable", "platform"),
    ]
    actor, after = one(
        filled, "select actor_id, after from audit_event where action = 'stock.transfer' and entity_id = :ref", ref=ref
    )
    assert str(actor) == str(storekeeper) and after == json
    assert f"From {SOURCE} · lot {source_lot}" in batch_provenance, (
        f"Batch {batch} at {DESTINATION} must show source place {SOURCE} and source lot {source_lot}."
    )
