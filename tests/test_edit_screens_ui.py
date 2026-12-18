"""Browser tests of changing a bill of materials and an order's quantity on the screen (no file sent again), on Apex
planned here: the Planner saves copper wire at 20 kg per pump as a new version, and the storekeeper raises an open
production order to 60 from the Demand screen's Open orders."""

import re
from collections.abc import Iterator
from decimal import Decimal
from typing import Any

import pytest
from playwright.sync_api import expect
from sqlalchemy import text
from test_bom_edit import World, make_world, set_profile
from test_main_ui import LAPTOP, open_app, sign_in
from test_web_shell import URL, browser, serve  # noqa: F401 - fixtures

from p2p.platform import demo, routing, tenants


@pytest.fixture(scope="module")
def server(control_db: str) -> Iterator[Any]:
    with serve(business_day="2026-11-06") as proc:  # the day the demo's orders are planned around
        yield proc


@pytest.fixture(scope="module")
def apex(server: Any, tmp_path_factory: pytest.TempPathFactory) -> Iterator[World]:
    w = make_world(tmp_path_factory.mktemp("ui"))
    set_profile(w.db, "manufacturing_standalone")
    try:
        yield w
    finally:
        w.db.close()
        routing.clear_engine_cache()
        tenants.drop_tenant(w.slug)


def test_the_planner_changes_copper_wire_to_20_kg_and_the_bill_shows_the_new_version(apex: World, browser: Any) -> None:  # noqa: F811
    old = apex.db.execute(text("select max(version) from bom where parent_item_code = 'FG-01'")).scalar_one()
    page = open_app(browser, LAPTOP)
    sign_in(page, f"planner@{apex.domain}", demo.DEV_PASSWORD)
    page.goto(f"{URL}/#/boms/FG-01")
    page.get_by_role("button", name="Edit bill").click()
    editor = page.locator("[data-bom-editor]")
    editor.get_by_label("Quantity per of RM-08").fill("20")
    editor.get_by_label("Reason").fill("Thicker coil")
    with page.expect_response(lambda r: r.url.endswith("/api/bom/FG-01") and r.request.method == "PUT") as saved:
        editor.get_by_role("button", name="Save new version").click()
    assert saved.value.ok, saved.value.text()
    expect(page.locator("[data-bom-full]")).to_contain_text("20")
    expect(page.locator("[data-bom-editor]")).to_have_count(0)
    apex.db.rollback()
    row = apex.db.execute(
        text(
            "select b.version, l.qty_per, b.source from bom b join bom_line l on l.bom_id = b.id "
            "where b.parent_item_code = 'FG-01' and l.component_item_code = 'RM-08' order by b.version desc limit 1"
        )
    ).one()
    assert (row.version, row.qty_per, row.source) == (
        old + 1,
        Decimal("20.0000"),
        "platform",
    )
    assert [p for p in page.problems if "401" not in p] == []  # type: ignore[attr-defined]


def test_the_storekeeper_raises_an_open_production_order_from_the_demand_screen(apex: World, browser: Any) -> None:  # noqa: F811
    page = open_app(browser, LAPTOP)
    sign_in(page, f"operations@{apex.domain}", demo.DEV_PASSWORD)
    page.goto(f"{URL}/#/demand?tab=orders")
    orders = page.get_by_role("table", name="Production orders", exact=True)
    row = orders.locator('tr[data-dm-order="PRO-CKN-2627-00001"]')
    expect(row).to_contain_text("50")
    row.get_by_role("button", name="Change").click()
    form = page.locator("[data-dm-order-edit]")
    form.get_by_label("Quantity").fill("60")
    form.get_by_label("Reason").fill("Customer added ten pumps")
    with page.expect_response(re.compile(r"/api/demand/production-orders/PRO-CKN-2627-00001$")) as saved:
        form.get_by_role("button", name="Save change").click()
    assert saved.value.ok, saved.value.text()
    expect(page.get_by_role("table", name="Production orders", exact=True).locator(
        'tr[data-dm-order="PRO-CKN-2627-00001"]')).to_contain_text("60")  # fmt: skip
    apex.db.rollback()
    qty = apex.db.execute(text("select qty from production_order where order_no = 'PRO-CKN-2627-00001'")).scalar()
    assert qty == Decimal(60)
    assert [p for p in page.problems if "401" not in p] == []  # type: ignore[attr-defined]
