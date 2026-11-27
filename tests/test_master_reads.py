"""What the master-data screens read: items with make/buy, lead time, usable stock and batch/certificate requirements,
a bill of materials level by level with its quantities as text, nowhere to see an unknown item or an empty BOM, and one
company never seeing another's."""

import uuid
from collections.abc import Iterator
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.orm import Session

from p2p.main import app
from p2p.platform import routing, tenants, users
from p2p.platform.tokens import create_access_token

client = TestClient(app)
PASSWORD = "correct horse battery"


def _company() -> tuple[str, Session]:
    slug = "mb" + uuid.uuid4().hex[:8]
    assert tenants.create_tenant(slug, load_reference=False).ok
    return slug, Session(routing.engine_for(slug))


def _headers(slug: str, role: str = "Buyer") -> dict[str, str]:
    """A person who may read the master data: 0214 grants `master.view` to the Buyer, Store, Approver, Admin and Planner."""
    uid = users.create_user(slug, f"u{uuid.uuid4().hex[:6]}@example.com", PASSWORD, "Person", role)
    return {"Authorization": f"Bearer {create_access_token(uid, slug, role)}"}


def _masters(db: Session) -> None:
    """One plant and one store, a pump made from a motor assembly and a bearing, and stock of the bearing at both places."""
    db.execute(
        text("insert into item_category (code, name, kind, stocked) values ('RAW', 'Raw materials', 'goods', true)")
    )
    db.execute(
        text(
            "insert into location (code, name, type, city, state_code) values "
            "('PLT-A', 'Plant, Chakan', 'plant', 'Pune', '27'), "
            "('STR-A', 'Central store', 'store', 'Pune', '27')"
        )
    )
    db.execute(
        text(
            "insert into item (code, name, description, category_code, kind, base_uom, purchase_uom, moq, hsn_sac, "
            "abc_class, gst_rate_before, gst_rate_after, gst_rate_change_date, standard_price, default_lead_days, "
            "make_or_buy, low_level_code, lot_size_min, active) values "
            "('PMP-100', 'Pump 5 HP', 'Centrifugal pump, 5 HP', 'RAW', 'goods', 'NOS', null, null, null, null, "
            "null, null, null, 12000, 3, 'make', 0, null, true), "
            "('SMA-MOT', 'Motor assembly', 'Motor, shaft and bearings as one assembly', 'RAW', 'goods', 'NOS', null, "
            "null, null, null, null, null, null, 4200, 5, 'make', 1, null, true), "
            "('RM-06', 'Ball bearing 6204', 'Deep groove ball bearing 20x47x14 mm, sealed', 'RAW', 'goods', 'NOS', "
            "'BOX', 500, '848210', 'B', 18, 12, '2025-09-22', 38, 7, 'buy', 2, 100, true), "
            "('RM-07', 'Mechanical seal 18 mm', 'Single spring mechanical seal for 18 mm shaft', 'RAW', 'goods', "
            "'NOS', null, null, '848420', 'C', 18, 18, null, 95, 7, 'buy', 2, null, true)"
        )
    )
    db.execute(
        text(
            "insert into item_location (item_code, location_code, safety_stock, lead_days_override) "
            "values ('RM-06', 'PLT-A', 20, 12)"
        )
    )
    db.execute(
        text(
            "insert into stock_opening (item_code, location_code, qty, unit_cost, as_of) values "
            "('RM-06', 'PLT-A', 40, 38, '2026-11-01'), ('RM-06', 'STR-A', 10, 38, '2026-11-01')"
        )
    )
    bom = "insert into bom (parent_item_code, version, effective_from, status, source) values (:p, :v, :f, 'active', 'erp') returning id"
    lines = (
        "insert into bom_line (bom_id, line_no, component_item_code, qty_per, uom, scrap_pct) "
        "values (:b, :n, :c, :q, :u, :s)"
    )
    pump = db.execute(text(bom), {"p": "PMP-100", "v": 1, "f": "2026-01-01"}).scalar_one()
    db.execute(text(lines), {"b": pump, "n": 1, "c": "SMA-MOT", "q": Decimal("1"), "u": "NOS", "s": Decimal("2.5")})
    db.execute(text(lines), {"b": pump, "n": 2, "c": "RM-06", "q": Decimal("2"), "u": "NOS", "s": Decimal("0")})
    motor = db.execute(text(bom), {"p": "SMA-MOT", "v": 1, "f": "2026-01-01"}).scalar_one()
    db.execute(text(lines), {"b": motor, "n": 1, "c": "RM-06", "q": Decimal("4"), "u": "NOS", "s": Decimal("0")})
    db.execute(text(lines), {"b": motor, "n": 2, "c": "RM-07", "q": Decimal("8"), "u": "NOS", "s": Decimal("0")})
    # a second pump whose version 1 has ended and whose version 2 is in force: the highest version in the window wins
    old = db.execute(text(bom), {"p": "PMP-200", "v": 1, "f": "2026-01-01"}).scalar_one()
    db.execute(text("update bom set effective_to = '2026-06-30' where id = :i"), {"i": old})
    db.execute(text(lines), {"b": old, "n": 1, "c": "RM-06", "q": Decimal("1"), "u": "NOS", "s": Decimal("0")})
    new = db.execute(text(bom), {"p": "PMP-200", "v": 2, "f": "2026-07-01"}).scalar_one()
    db.execute(text(lines), {"b": new, "n": 1, "c": "RM-07", "q": Decimal("3"), "u": "NOS", "s": Decimal("0")})
    db.commit()


def _batch_masters(db: Session) -> None:
    """An RM lot whose category needs a certificate, a PM lot whose category does not, and an ordinary item."""
    db.execute(
        text(
            "insert into item_category (code, name, kind, stocked, certificate_required) values "
            "('RM', 'Raw materials', 'goods', true, true), "
            "('PM', 'Packing materials', 'goods', true, false), "
            "('STD', 'General supplies', 'goods', true, false)"
        )
    )
    db.execute(
        text(
            "insert into item (code, name, category_code, kind, base_uom, stocked, batch_controlled, "
            "shelf_life_days, active) values "
            "('RM-10', 'Steel casting', 'RM', 'goods', 'KGS', true, true, 180, true), "
            "('PM-10', 'Carton', 'PM', 'goods', 'NOS', true, true, null, true), "
            "('ST-10', 'Printer paper', 'STD', 'goods', 'NOS', true, false, null, true)"
        )
    )
    db.commit()


@pytest.fixture(scope="module")
def company(control_db: str) -> Iterator[tuple[str, Session]]:
    slug, db = _company()
    _masters(db)
    yield slug, db
    db.close()


@pytest.fixture(scope="module")
def reader(company: tuple[str, Session]) -> dict[str, str]:
    return _headers(company[0])


@pytest.fixture(scope="module")
def batch_headers(control_db: str) -> Iterator[dict[str, str]]:
    slug, db = _company()
    try:
        _batch_masters(db)
        yield _headers(slug)
    finally:
        db.close()


def test_an_item_carries_make_or_buy_the_lead_time_at_the_plant_and_usable_stock(
    company: tuple[str, Session], reader: dict[str, str]
) -> None:
    resp = client.get("/api/masters/items", headers=reader)

    assert resp.status_code == 200
    body = resp.json()
    assert body["total"] == 4
    bearing = next(i for i in body["items"] if i["code"] == "RM-06")
    assert bearing["make_or_buy"] == "buy"
    assert bearing["lead_days"] == 12  # the plant's override, not the item's 7
    assert bearing["lot_size_min"] == "100.0000"
    assert bearing["low_level_code"] == 2
    assert bearing["safety_stock"] == "20.0000"
    assert bearing["on_hand"] == "40.0000"  # the plant only: the store's 10 is another place
    assert bearing["has_bom"] is False
    # the platform-owned fields the Items screen shows read-only, the GST rate as it stands today
    assert bearing["gst_rate"] == "12.00"  # 12% from 22 Sep 2025, 18% before
    assert bearing["hsn_sac"] == "848210"
    assert bearing["abc_class"] == "B"
    assert bearing["description"] == "Deep groove ball bearing 20x47x14 mm, sealed"
    assert bearing["purchase_uom"] == "BOX"
    assert bearing["moq"] == 500
    pump = next(i for i in body["items"] if i["code"] == "PMP-100")
    assert pump["make_or_buy"] == "make"
    assert pump["lead_days"] == 3
    assert pump["has_bom"] is True
    assert pump["gst_rate"] is None  # no rate on this item: nothing is invented
    assert pump["hsn_sac"] is None
    assert pump["purchase_uom"] is None


def test_the_item_list_can_be_searched_and_narrowed_to_what_is_made(
    company: tuple[str, Session], reader: dict[str, str]
) -> None:
    made = client.get("/api/masters/items?make_or_buy=make", headers=reader).json()
    assert [i["code"] for i in made["items"]] == ["PMP-100", "SMA-MOT"]

    found = client.get("/api/masters/items?search=bearing", headers=reader).json()
    assert [i["code"] for i in found["items"]] == ["RM-06"]


def test_one_item_comes_with_its_bill_of_materials_level_by_level(
    company: tuple[str, Session], reader: dict[str, str]
) -> None:
    resp = client.get("/api/masters/items/PMP-100", headers=reader)

    assert resp.status_code == 200
    body = resp.json()
    assert body["code"] == "PMP-100"
    assert body["gst_rate"] is None  # the detail carries the platform-owned fields too
    assert body["bom"]["version"] == 1
    assert body["bom"]["status"] == "active"
    assert body["bom"]["effective_from"] == "2026-01-01"
    lines = body["bom"]["lines"]
    assert [(line["component_item_code"], line["level"]) for line in lines] == [
        ("SMA-MOT", 1),
        ("RM-06", 2),
        ("RM-07", 2),
        ("RM-06", 1),
    ]
    assert lines[0]["qty_per"] == "1.0000"
    assert lines[0]["scrap_pct"] == "2.5000"
    assert lines[0]["component_name"] == "Motor assembly"
    assert lines[0]["make_or_buy"] == "make"
    assert all(isinstance(line["qty_per"], str) for line in lines)


def test_an_unknown_item_is_not_found_and_says_so(company: tuple[str, Session], reader: dict[str, str]) -> None:
    resp = client.get("/api/masters/items/NOPE-1", headers=reader)

    assert resp.status_code == 404
    assert resp.json()["detail"] == "There is no item NOPE-1."


def test_every_parent_is_listed_with_the_version_in_force(company: tuple[str, Session], reader: dict[str, str]) -> None:
    resp = client.get("/api/bom", headers=reader)

    assert resp.status_code == 200
    body = resp.json()
    assert [(b["parent_item_code"], b["version"], b["lines"]) for b in body] == [
        ("PMP-100", 1, 2),
        ("PMP-200", 2, 1),
        ("SMA-MOT", 1, 2),
    ]
    assert body[0]["source"] == "erp"
    assert body[0]["synced_at"] is None  # no ERP sync has run in this company

    tree = client.get("/api/bom/PMP-200", headers=reader).json()
    assert [line["component_item_code"] for line in tree["lines"]] == ["RM-07"]


def test_an_item_without_a_bill_of_materials_has_no_bom_to_read(
    company: tuple[str, Session], reader: dict[str, str]
) -> None:
    assert client.get("/api/masters/items/RM-06", headers=reader).json()["bom"] is None

    resp = client.get("/api/bom/RM-06", headers=reader)
    assert resp.status_code == 404
    assert resp.json()["detail"] == "There is no bill of materials in force for RM-06."


def test_the_places_show_how_many_items_they_hold(company: tuple[str, Session], reader: dict[str, str]) -> None:
    body = client.get("/api/masters/locations", headers=reader).json()

    assert [(loc["code"], loc["type"], loc["items"], loc["on_hand_usably"]) for loc in body] == [
        ("PLT-A", "plant", 1, "40.0000"),
        ("STR-A", "store", 1, "10.0000"),
    ]
    assert [(loc["source"], loc["synced_at"]) for loc in body] == [(None, None), (None, None)]  # no ERP sync yet


def test_a_role_without_master_view_is_refused(company: tuple[str, Session]) -> None:
    resp = client.get("/api/masters/items", headers=_headers(company[0], "Requester"))

    assert resp.status_code == 403


def test_a_finished_sync_is_what_lets_a_row_say_where_it_came_from(control_db: str) -> None:
    """No sync yet: no source. Once the ERP has synced, items and places carry it, with the time it finished."""
    slug, db = _company()
    try:
        _masters(db)
        db.execute(text("insert into erp_connection (name, system) values ('SAP S/4HANA (simulated)', 'sap')"))
        db.execute(
            text(
                "insert into erp_sync_run (connection_id, status, finished_at) "
                "values ((select min(id) from erp_connection), 'done', '2026-11-05T06:12:00+00:00')"
            )
        )
        db.commit()
        headers = _headers(slug)

        items = client.get("/api/masters/items", headers=headers).json()["items"]
        places = client.get("/api/masters/locations", headers=headers).json()

        assert {i["source"] for i in items} == {"erp"}
        assert len({i["synced_at"] for i in items}) == 1
        assert items[0]["synced_at"].startswith("2026-11-05T")
        assert len({(p["source"], p["synced_at"]) for p in places}) == 1
        assert (places[0]["source"], places[0]["synced_at"]) == ("erp", items[0]["synced_at"])
    finally:
        db.close()


def test_the_planner_is_granted_master_view_by_the_migration(company: tuple[str, Session]) -> None:
    """The planner sign-in comes with its person (stream A); the permission the screens need is already granted."""
    _, db = company
    assert db.execute(text("select 1 from role_permission where role = 'Planner' and action = 'master.view'")).first()


def test_one_company_never_sees_another_s_items(company: tuple[str, Session]) -> None:
    # given another company with its own reader and none of the first company's items
    other, other_db = _company()
    try:
        other_reader = _headers(other)
        mine = client.get("/api/masters/items", headers=_headers(company[0])).json()

        # then its item list is empty and the first company's pump is not there to read
        assert mine["total"] == 4
        assert client.get("/api/masters/items", headers=other_reader).json()["items"] == []
        assert client.get("/api/masters/items/PMP-100", headers=other_reader).status_code == 404
        assert client.get("/api/bom/PMP-100", headers=other_reader).status_code == 404
    finally:
        other_db.close()


def test_a_batch_controlled_rm_item_reports_its_certificate_and_shelf_life(batch_headers: dict[str, str]) -> None:
    # given a batch-controlled raw material in a category whose every batch needs a certificate
    listed = client.get("/api/masters/items", headers=batch_headers).json()["items"]
    detail = client.get("/api/masters/items/RM-10", headers=batch_headers).json()

    # then both the list and the detail show what the goods receipt needs to ask for
    for item in (next(i for i in listed if i["code"] == "RM-10"), detail):
        assert item["batch_controlled"] is True
        assert item["certificate_required"] is True
        assert item["shelf_life_days"] == 180


def test_a_pm_item_reports_its_own_certificate_requirement(batch_headers: dict[str, str]) -> None:
    # given a batch-controlled packing material whose category does not ask for a certificate
    listed = client.get("/api/masters/items", headers=batch_headers).json()["items"]
    detail = client.get("/api/masters/items/PM-10", headers=batch_headers).json()

    # then it does not inherit the raw material's requirement, and has no shelf life to report
    for item in (next(i for i in listed if i["code"] == "PM-10"), detail):
        assert item["batch_controlled"] is True
        assert item["certificate_required"] is False
        assert item["shelf_life_days"] is None


def test_a_non_batch_item_keeps_its_existing_fields_and_defaults_the_new_ones(
    batch_headers: dict[str, str],
) -> None:
    listed = client.get("/api/masters/items", headers=batch_headers).json()["items"]
    item = next(i for i in listed if i["code"] == "ST-10")
    detail = client.get("/api/masters/items/ST-10", headers=batch_headers).json()

    # then the batch fields are harmless defaults, and nothing an existing screen reads has changed
    assert {k: item[k] for k in ("batch_controlled", "certificate_required", "shelf_life_days")} == {
        "batch_controlled": False,
        "certificate_required": False,
        "shelf_life_days": None,
    }
    expected = {
        "code": "ST-10",
        "name": "Printer paper",
        "description": None,
        "category_code": "STD",
        "kind": "goods",
        "base_uom": "NOS",
        "purchase_uom": None,
        "moq": None,
        "standard_price": None,
        "gst_rate": None,
        "hsn_sac": None,
        "abc_class": None,
        "make_or_buy": "buy",
        "lead_days": None,
        "lot_size_min": None,
        "low_level_code": None,
        "safety_stock": None,
        "on_hand": "0.0000",
        "has_bom": False,
        "source": None,
        "synced_at": None,
    }
    assert {
        k: v for k, v in item.items() if k not in ("batch_controlled", "certificate_required", "shelf_life_days")
    } == expected
    assert {k: v for k, v in detail.items() if k != "bom"} == {
        **expected,
        "batch_controlled": False,
        "certificate_required": False,
        "shelf_life_days": None,
    }
