"""The dashboards and records read their figures from the tenant's recorded work."""

from datetime import date
from decimal import Decimal
from io import BytesIO

from openpyxl import load_workbook
from pytest import MonkeyPatch
from sqlalchemy import text
from sqlalchemy.orm import Session
from test_observation_security import _person, client
from test_orders import shop  # noqa: F401 - fixture
from test_receiving import TODAY, _receive, _sent, store  # noqa: F401 - fixture
from test_sourcing import Outbox, db, outbox  # noqa: F401 - fixtures

from p2p.formulas import kpis
from p2p.platform import workspace_api
from p2p.receiving import goods

DATES = {"start": "2020-01-01", "end": "2030-01-01"}


def test_purchasing_figures_count_only_orders_in_the_plant_heads_scope(store: Session, outbox: Outbox) -> None:  # noqa: F811
    local, logins = _sent(store)
    remote, _ = _sent(store, qty="20", logins=logins)
    store.execute(text("insert into location (code, name) values ('FIG-REMOTE', 'Other plant')"))
    store.execute(text("update po set ship_to_location = 'FIG-REMOTE' where no = :no"), {"no": remote})
    store.execute(text("update po set touchless = true where no = :no"), {"no": local})
    store.commit()
    plant = _person(store, "FIG-PLANT", "Approver", "Plant Head", "WH-BLR")
    response = client.get("/api/workspace/purchasing-figures", params=DATES, headers=plant)
    assert response.status_code == 200, response.text
    figures = response.json()
    assert (figures["orders"], figures["spend"], figures["touchless_pct"]) == (1, "1000.00", "100.0")
    assert [point["amount"] for point in figures["monthly_spend"]] == ["1000.00"]
    outside = client.get("/api/workspace/purchasing-figures", params={**DATES, "location": "FIG-REMOTE"}, headers=plant)
    assert outside.status_code == 200 and outside.json()["spend"] is None


def test_excel_download_contains_report_tabs_and_keeps_supplier_names_as_text(store: Session, outbox: Outbox) -> None:  # noqa: F811
    _sent(store)
    store.execute(text("update supplier set trade_name = '=Test supplier' where code = 'S1'"))
    store.commit()
    manager = _person(store, "FIG-BUY-MGR", "Approver", "Purchase Manager")
    response = client.get("/api/workspace/report-download", params=DATES, headers=manager)
    assert response.status_code == 200, response.text
    book = load_workbook(BytesIO(response.content), read_only=True)
    try:
        assert book.sheetnames == [
            "Overview",
            "Spend by category",
            "Top suppliers",
            "Savings",
            "Supplier performance",
            "Cycle time",
        ]
        supplier = next(book["Top suppliers"].iter_rows(min_row=3))[0]
        assert supplier.value == "=Test supplier" and supplier.data_type == "s"
    finally:
        book.close()
    requester = _person(store, "FIG-REQUESTER", "Requester", "Requester")
    assert client.get("/api/workspace/report-download", params=DATES, headers=requester).status_code == 403


def test_supplier_figures_return_recorded_expiry_msme_and_monthly_issued_spend(
    store: Session, outbox: Outbox, monkeypatch: MonkeyPatch
) -> None:
    _sent(store)
    store.execute(text("update supplier set msme_category = 'small' where code = 'S1'"))
    store.execute(text("update supplier_document set expires_on = '2026-11-25' where supplier_code = 'S1'"))
    store.execute(text("update po set sent_at = '2026-11-02 10:00+05:30' where supplier_code = 'S1'"))
    store.commit()
    monkeypatch.setattr(workspace_api, "business_today", lambda: date(2026, 11, 6))
    buyer = _person(store, "FIG-BUY", "Buyer", "Buyer")
    response = client.get("/api/workspace/supplier-figures", params={"supplier": "S1"}, headers=buyer)
    assert response.status_code == 200, response.text
    (row,) = response.json()["suppliers"]
    assert row["msme"] == "small" and row["documents"] == "expiring"
    assert row["expires_on"] == "2026-11-25" and row["on_time_pct"] is None
    assert response.json()["spend"] == [{"month": "2026-11", "amount": "1000.00"}]


def test_stock_cover_uses_recorded_issues_and_projects_only_remaining_free_stock(store: Session, monkeypatch) -> None:  # noqa: F811
    monkeypatch.setattr(workspace_api, "business_today", lambda: date(2026, 11, 10))
    store.execute(
        text("""
        insert into stock_opening (item_code, location_code, qty, as_of)
        values ('A', 'WH-BLR', 103, '2026-10-01')
        on conflict (item_code, location_code) do update set qty = excluded.qty, as_of = excluded.as_of
    """)
    )
    store.execute(
        text("""
        insert into stock_movement (id, item_code, location_code, date, type, qty)
        values ('FIG-ISSUE', 'A', 'WH-BLR', '2026-11-09', 'issue', 90)
    """)
    )
    store.commit()
    keeper = _person(store, "FIG-STORES", "Store", "Storekeeper")
    response = client.get("/api/workspace/stock-cover", params={"item": "A", "location": "WH-BLR"}, headers=keeper)
    assert response.status_code == 200, response.text
    (row,) = response.json()["lines"]
    assert row["days_of_cover"] == "13.0"
    assert len(row["projection"]) == 15 and row["projection"][-1]["quantity"] == "0.0"
    assert response.json()["movements"][0]["id"] == "FIG-ISSUE"
    assert Decimal(str(response.json()["movements"][0]["quantity"])) == Decimal("-90")
    assert kpis.cover_days(Decimal(13), None, 90) is None


def test_quality_figures_use_completed_inspections_and_retain_the_supplier(
    store: Session, outbox: Outbox, monkeypatch
) -> None:  # noqa: F811
    monkeypatch.setattr(workspace_api, "business_today", lambda: TODAY)
    store.execute(text("update item set inspection_required = true where code = 'A'"))
    store.commit()
    order, logins = _sent(store)
    posted = _receive(store, order, "10")
    goods.inspect(
        store,
        posted.no,
        [goods.Decision(1, Decimal(8), Decimal(2), "Out of specification")],
        logins["director"],
        as_of=TODAY,
    )
    quality = _person(store, "FIG-QUALITY", "Quality", "Quality")
    response = client.get("/api/workspace/quality-figures", params={"location": "WH-BLR"}, headers=quality)
    assert response.status_code == 200, response.text
    data = response.json()
    assert data["inspected"] == 1 and data["accepted_pct"] == "0.0"
    assert len(data["suppliers"]) == 1 and data["suppliers"][0]["rejected_pct"] == "100.0"


def test_where_used_reads_only_the_current_bom_version(store: Session, monkeypatch) -> None:  # noqa: F811
    monkeypatch.setattr(workspace_api, "business_today", lambda: date(2026, 11, 10))
    store.execute(
        text("""
        insert into bom (parent_item_code, version, effective_from) values
        ('A', 1, '2026-01-01'), ('A', 2, '2026-10-01'), ('A', 3, '2027-01-01')
    """)
    )
    store.execute(
        text("""
        insert into bom_line (bom_id, line_no, component_item_code, qty_per, uom)
        select id, 1, 'B', version, 'NOS' from bom where parent_item_code = 'A'
    """)
    )
    store.commit()
    planner = _person(store, "FIG-PLANNER", "Planner", "Planner")
    response = client.get("/api/workspace/item-usage", params={"item": "B"}, headers=planner)
    assert response.status_code == 200, response.text
    (row,) = response.json()["parents"]
    assert row["item_code"] == "A" and Decimal(str(row["qty_per"])) == 2
