"""The ERP connection: testing it, syncing the five things it sends, the run log, a retry and the plan-change event.

Given a tiny folder that stands in for the ERP (four items, a three-line bill of materials, stock, stock and one
production order — and, in the tests that check them, open orders), when the administrator syncs, then every row is in
the company's own tables, every row it sent has a record, and syncing the same rows again changes nothing but reports them
as unchanged. An open order is written as the acknowledged order it is, so MRP's own read of incoming supply sees it.
"""

import csv
import uuid
from collections.abc import Iterator
from datetime import date
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.orm import Session

from p2p.agents import autopilot
from p2p.erp import sync
from p2p.erp.simulated import SimulatedErp
from p2p.formulas.calendar import business_now
from p2p.main import app
from p2p.mrp import service as mrp_service
from p2p.platform import routing, tenants, users
from p2p.platform.sod import user
from p2p.platform.tokens import create_access_token

client = TestClient(app)
PASSWORD = "correct horse battery"

ITEMS = [
    {
        "code": "PMP-100",
        "name": "5 HP centrifugal pump",
        "description": "",
        "category_code": "RAW",
        "kind": "goods",
        "base_uom": "NOS",
        "purchase_uom": "NOS",
        "moq": "",
        "standard_price": "18000.0000",
        "default_lead_days": "",
        "make_or_buy": "make",
        "lot_size_min": "1",
        "low_level_code": "0",
    },  # fmt: skip
    {
        "code": "SMA-MOT",
        "name": "Motor assembly",
        "description": "",
        "category_code": "RAW",
        "kind": "goods",
        "base_uom": "NOS",
        "purchase_uom": "NOS",
        "moq": "",
        "standard_price": "9000.0000",
        "default_lead_days": "5",
        "make_or_buy": "make",
        "lot_size_min": "1",
        "low_level_code": "1",
    },  # fmt: skip
    {
        "code": "RM-06",
        "name": "Bearing 6206",
        "description": "Deep groove ball bearing",
        "category_code": "RAW",
        "kind": "goods",
        "base_uom": "NOS",
        "purchase_uom": "NOS",
        "moq": "50",
        "standard_price": "38.0000",
        "default_lead_days": "14",
        "make_or_buy": "buy",
        "lot_size_min": "50",
        "low_level_code": "2",
    },  # fmt: skip
    {
        "code": "RM-07",
        "name": "Oil seal 25x40",
        "description": "",
        "category_code": "RAW",
        "kind": "goods",
        "base_uom": "NOS",
        "purchase_uom": "NOS",
        "moq": "10",
        "standard_price": "12.5000",
        "default_lead_days": "10",
        "make_or_buy": "buy",
        "lot_size_min": "",
        "low_level_code": "2",
    },  # fmt: skip
]
BAD_ITEM = {
    "code": "RM-BAD", "name": "Bad category", "description": "", "category_code": "NOPE", "kind": "goods",
    "base_uom": "NOS", "purchase_uom": "NOS", "moq": "", "standard_price": "1.0000",
    "default_lead_days": "", "make_or_buy": "buy", "lot_size_min": "", "low_level_code": "",
}  # fmt: skip
BOM = [
    {"parent_item_code": "PMP-100", "version": "1", "effective_from": "2026-01-01", "status": "active",
     "line_no": "10", "component_item_code": "SMA-MOT", "qty_per": "1.0000", "uom": "NOS", "scrap_pct": "0"},
    {"parent_item_code": "PMP-100", "version": "1", "effective_from": "2026-01-01", "status": "active",
     "line_no": "20", "component_item_code": "RM-06", "qty_per": "4.0000", "uom": "NOS", "scrap_pct": "2"},
    {"parent_item_code": "SMA-MOT", "version": "1", "effective_from": "2026-01-01", "status": "active",
     "line_no": "10", "component_item_code": "RM-07", "qty_per": "2.0000", "uom": "NOS", "scrap_pct": "0"},
]  # fmt: skip
BAD_BOM = {"parent_item_code": "PMP-100", "version": "1", "effective_from": "2026-01-01", "status": "active",
           "line_no": "30", "component_item_code": "RM-NOPE", "qty_per": "1.0000", "uom": "NOS", "scrap_pct": "0"}  # fmt: skip
STOCK = [
    {"item_code": "RM-06", "location_code": "PLT", "qty": "85.0000"},
    {"item_code": "RM-07", "location_code": "PLT", "qty": "10.0000"},
]
BAD_STOCK = {"item_code": "RM-NOPE", "location_code": "PLT", "qty": "5.0000"}
OPEN_POS = [
    {"po_no": "PO-9001", "supplier_code": "SUP-001", "location_code": "PLT", "item_code": "RM-06", "qty": "100",
     "uom": "NOS", "price": "38.0000", "promised_date": "2026-12-01", "status": "acknowledged"},
]  # fmt: skip
BAD_SUPPLIER_PO = {**OPEN_POS[0], "po_no": "PO-9002", "supplier_code": "SUP-999"}
BAD_ITEM_PO = {**OPEN_POS[0], "po_no": "PO-9003", "item_code": "RM-NOPE"}
PLAN = [
    {"order_no": "MO-9001", "product_code": "PMP-100", "qty": "50.0000", "need_by": "2026-12-10",
     "location_code": "PLT", "reason": "monthly plan"},
]  # fmt: skip
COLUMNS = {
    "items.csv": ("code,name,description,category_code,kind,base_uom,purchase_uom,moq,standard_price,"
                  "default_lead_days,make_or_buy,lot_size_min,low_level_code"),
    "bom.csv": ("parent_item_code,version,effective_from,status,line_no,component_item_code,qty_per,uom,scrap_pct"),
    "stock_on_hand.csv": "item_code,location_code,qty",
    "open_pos.csv": "po_no,supplier_code,location_code,item_code,qty,uom,price,promised_date,status",
    "production_plan.csv": "order_no,product_code,qty,need_by,location_code,reason",
}  # fmt: skip


def _write(
    folder: Path,
    *,
    items: list[dict[str, Any]] | None = None,
    bom: list[dict[str, Any]] | None = None,
    stock: list[dict[str, Any]] | None = None,
    pos: list[dict[str, Any]] | None = None,
    plan: list[dict[str, Any]] | None = None,
) -> Path:
    """The five files the simulated ERP reads, in `<folder>/erp/` (no open orders unless one is asked for)."""
    erp = folder / "erp"
    erp.mkdir(parents=True, exist_ok=True)
    files = {
        "items.csv": items if items is not None else ITEMS,
        "bom.csv": bom if bom is not None else BOM,
        "stock_on_hand.csv": stock if stock is not None else STOCK,
        "open_pos.csv": pos if pos is not None else [],
        "production_plan.csv": plan if plan is not None else PLAN,
    }
    for name, rows in files.items():
        with (erp / name).open("w", encoding="utf-8", newline="") as f:
            writer = csv.DictWriter(f, fieldnames=COLUMNS[name].split(","))
            writer.writeheader()
            writer.writerows(rows)
    return folder


class Shop:
    """A company set up enough to sync into: a stock location, a category, a supplier and an administrator."""

    def __init__(self, folder: Path) -> None:
        self.slug = "e" + uuid.uuid4().hex[:8]
        assert tenants.create_tenant(self.slug, load_reference=False).ok
        self.db = Session(routing.engine_for(self.slug))
        self.db.execute(
            text(
                "insert into location (code, name, is_stock_location, gstin, state_code) "
                "values ('PLT', 'Plant', true, '27AAACA1234A1Z5', 'MH')"
            )
        )
        self.db.execute(text("insert into item_category (code, name) values ('RAW', 'Raw materials')"))
        self.db.execute(
            text(
                "insert into supplier (code, legal_name, gstin, state_code, gst_reg_type, status) "
                "values ('SUP-001', 'Deccan Castings', '27AABCU9603R1ZM', '27', 'regular', 'active')"
            )
        )
        self.db.commit()
        self.admin = users.create_user(
            self.slug, f"admin{uuid.uuid4().hex[:6]}@example.com", PASSWORD, "Admin Person", "Admin"
        )
        self.folder = _write(folder)
        self.connection = sync.ensure_connection(
            self.db, user(self.admin), dataset=self.folder, exported_at=business_now()
        )

    def sync(self, **kwargs: Any) -> dict[str, Any]:
        return sync.sync(self.db, user(self.admin), **kwargs)

    def taxed(self) -> None:
        """The items taken in, then the rate the platform's own master keeps: the ERP sends no GST rate, so the
        administrator's master has it (the demo imports the masters first, which is where these rates come from)."""
        self.sync(entities=["item_master"])
        self.db.execute(text("update item set gst_rate_before = 18, gst_rate_after = 18"))
        self.db.commit()

    def records(self, run_id: int) -> list[dict[str, Any]]:
        return sync.run_detail(self.db, run_id)["records"]

    def headers(self, uid: int, role: str) -> dict[str, str]:
        return {"Authorization": f"Bearer {create_access_token(uid, self.slug, role)}"}


@pytest.fixture
def shop(control_db: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Shop]:
    monkeypatch.setattr(autopilot, "stage_mode", lambda db, stage, on: "erp")
    made = Shop(tmp_path)
    yield made
    made.db.close()
    routing.clear_engine_cache()


def test_a_sync_loads_items_bom_stock_and_the_plan(shop: Shop) -> None:
    result = shop.sync()
    assert result["status"] == "complete"
    assert result["counts"] == {"loaded": 8, "updated": 2, "rejected": 0, "ignored": 0, "unchanged": 0}
    assert result["last_sync_at"] is not None
    # the four fields MRP needs, on the item itself
    made = shop.db.execute(
        text("select make_or_buy, default_lead_days, lot_size_min, low_level_code from item where code = 'RM-06'")
    ).one()
    assert [str(v) for v in made] == ["buy", "14", "50.0000", "2"]
    # the bill of materials, with its scrap
    lines = shop.db.execute(
        text(
            "select l.component_item_code, l.qty_per, l.scrap_pct from bom_line l "
            "join bom b on b.id = l.bom_id where b.parent_item_code = 'PMP-100' order by l.line_no"
        )
    ).all()
    assert [(r[0], str(r[1]), str(r[2])) for r in lines] == [
        ("SMA-MOT", "1.0000", "0.0000"),
        ("RM-06", "4.0000", "2.0000"),
    ]
    # stock, as the store's own count posts it
    on_hand = shop.db.execute(
        text("select on_hand from stock_level where item_code = 'RM-06' and location_code = 'PLT'")
    ).scalar()
    assert Decimal(on_hand) == Decimal("85")
    movements = shop.db.execute(
        text("select type, qty, ref_doc, source from stock_movement where item_code = 'RM-06'")
    ).all()
    assert [str(m[1]) for m in movements] == ["85.0000"]
    assert movements[0][0] == "adjust" and movements[0][3] == "platform"
    # the production plan, from one demand import
    order = shop.db.execute(text("select order_no, product_code, qty, need_by, status from production_order")).one()
    assert [str(v) for v in order] == ["MO-9001", "PMP-100", "50.0000", "2026-12-10", "open"]
    assert shop.db.execute(text("select count(*) from demand_import")).scalar() == 1
    # and every row the ERP sent left a record
    assert len(shop.records(result["run_id"])) == 10


def test_a_row_the_erp_sends_badly_is_kept_with_its_reason(shop: Shop) -> None:
    _write(shop.folder, items=[*ITEMS, BAD_ITEM], bom=[*BOM, BAD_BOM], stock=[*STOCK, BAD_STOCK])
    result = shop.sync()
    assert result["entities"]["item_master"]["counts"] == {
        "loaded": 4,
        "updated": 0,
        "rejected": 1,
        "ignored": 0,
        "unchanged": 0,
    }
    assert result["entities"]["bom"]["counts"] == {
        "loaded": 3,
        "updated": 0,
        "rejected": 1,
        "ignored": 0,
        "unchanged": 0,
    }
    assert result["entities"]["stock"]["counts"] == {
        "loaded": 0,
        "updated": 2,
        "rejected": 1,
        "ignored": 0,
        "unchanged": 0,
    }
    rejected = {r["entity"]: r for r in shop.records(result["run_id"]) if r["outcome"] == "rejected"}
    assert rejected["item_master"]["key"] == "RM-BAD"
    assert rejected["item_master"]["reason"] == "category NOPE is not an item category"
    assert rejected["bom"]["reason"] == "component RM-NOPE is not an item"
    assert rejected["stock"]["key"] == "RM-NOPE@PLT"
    assert rejected["stock"]["reason"] == "RM-NOPE is not an item"
    # what was good is still in the company
    assert shop.db.execute(text("select count(*) from item")).scalar() == 4
    assert shop.db.execute(text("select count(*) from bom_line")).scalar() == 3


def test_a_second_sync_reports_unchanged_without_writing_business_rows(shop: Shop) -> None:
    shop.sync()
    counts_before = {
        table: shop.db.execute(text(f"select count(*) from {table}")).scalar()  # noqa: S608 - a fixed table name
        for table in ("item", "bom", "bom_line", "stock_movement", "production_order", "demand_import")
    }
    again = shop.sync()
    assert again["entities"]["item_master"]["counts"] == {
        "loaded": 0,
        "updated": 0,
        "rejected": 0,
        "ignored": 0,
        "unchanged": 4,
    }
    assert again["entities"]["bom"]["counts"] == {
        "loaded": 0,
        "updated": 0,
        "rejected": 0,
        "ignored": 0,
        "unchanged": 3,
    }
    assert again["entities"]["stock"]["counts"] == {
        "loaded": 0,
        "updated": 0,
        "rejected": 0,
        "ignored": 0,
        "unchanged": 2,
    }
    assert {r["reason"] for r in shop.records(again["run_id"]) if r["entity"] == "stock"} == {
        "the shelf already agrees"
    }
    assert again["entities"]["production_plan"]["counts"] == {
        "loaded": 0,
        "updated": 0,
        "rejected": 0,
        "ignored": 0,
        "unchanged": 1,
    }
    after = {
        table: shop.db.execute(text(f"select count(*) from {table}")).scalar()  # noqa: S608
        for table in ("item", "bom", "bom_line", "stock_movement", "production_order")
    }
    assert after == {table: rows for table, rows in counts_before.items() if table != "demand_import"}
    assert shop.db.execute(text("select count(*) from demand_import")).scalar() == counts_before["demand_import"]
    # a changed quantity from the ERP is applied as an update, not a second order
    _write(
        shop.folder,
        plan=[{**PLAN[0], "qty": "60.0000"}],
    )
    changed = shop.sync(entities=["production_plan"])
    assert changed["entities"]["production_plan"]["counts"] == {
        "loaded": 0,
        "updated": 1,
        "rejected": 0,
        "ignored": 0,
        "unchanged": 0,
    }
    assert (
        str(shop.db.execute(text("select qty from production_order where order_no = 'MO-9001'")).scalar()) == "60.0000"
    )
    assert shop.db.execute(text("select count(*) from production_order")).scalar() == 1


def _connection_for(slug: str) -> tuple[Session, int]:
    """A company with no connection yet, so the dataset the connector gets is the one under test."""
    assert tenants.create_tenant(slug, load_reference=False).ok
    db = Session(routing.engine_for(slug))
    admin = users.create_user(slug, f"admin{uuid.uuid4().hex[:6]}@example.com", PASSWORD, "Admin Person", "Admin")
    return db, int(sync.ensure_connection(db, user(admin), slug=slug))


def test_a_second_company_never_points_at_the_apex_dataset(control_db: str) -> None:
    db, connection = _connection_for("brightwave")
    try:
        config = db.execute(text("select config from erp_connection where id = :i"), {"i": connection}).scalar()
        assert str(config.get("dataset") or "").endswith("brightwave-v1")
        assert "apex-v1" not in str(config)
    finally:
        db.close()
        routing.clear_engine_cache()


def test_a_company_no_profile_describes_gets_no_dataset(control_db: str) -> None:
    db, connection = _connection_for("x" + uuid.uuid4().hex[:8])
    try:
        config = db.execute(text("select config from erp_connection where id = :i"), {"i": connection}).scalar()
        assert not (config or {}).get("dataset")
    finally:
        db.close()
        routing.clear_engine_cache()


def test_the_connection_answers_or_says_why_it_cannot(shop: Shop) -> None:
    assert SimulatedErp(shop.folder / "erp").test()["ok"] is True
    missing = SimulatedErp(shop.folder / "not-there")
    answer = missing.test()
    assert answer["ok"] is False
    assert "there is no folder" in answer["message"]
    # a connection whose folder is gone says so instead of failing the request
    other = shop.db.execute(
        text(
            "insert into erp_connection (name, system, kind, config) values "
            "('Gone', 'Other ERP', 'simulated', cast(:c as jsonb)) returning id"
        ),
        {"c": '{"dataset": "C:/no/such/place"}'},
    ).scalar_one()
    shop.db.commit()
    gone = sync.test_connection(shop.db, int(other))
    assert gone["ok"] is False and "there is no folder" in gone["message"]
    assert sync.test_connection(shop.db, shop.connection)["ok"] is True
    assert sync.test_connection(shop.db, shop.connection)["system"] == "ERP (simulated)"


def test_the_plan_change_event_raises_the_open_order(shop: Shop) -> None:
    shop.sync()
    moved = sync.plan_change(shop.db, user(shop.admin), product_code="PMP-100", qty_delta=Decimal("25"))
    assert moved["order_no"] == "MO-9001"
    assert moved["qty"] == "75"
    assert "75" in moved["message"]
    assert (
        str(shop.db.execute(text("select qty from production_order where order_no = 'MO-9001'")).scalar()) == "75.0000"
    )
    assert shop.db.execute(text("select count(*) from audit_event where action = 'erp.plan_change'")).scalar() == 1
    with pytest.raises(sync.ErpError, match="no open production order"):
        sync.plan_change(shop.db, user(shop.admin), product_code="PMP-200", qty_delta=Decimal("5"))


def test_the_plan_change_event_takes_the_first_open_order_when_none_is_named(shop: Shop) -> None:
    earlier = {**PLAN[0], "order_no": "MO-9002", "need_by": "2026-12-05"}
    later = {**PLAN[0], "need_by": "2026-12-20"}
    _write(shop.folder, plan=[later, earlier])
    shop.sync(entities=["item_master", "production_plan"])
    moved = sync.plan_change(shop.db, user(shop.admin), qty_delta=Decimal("10"))
    assert moved["order_no"] == "MO-9002" and moved["product_code"] == "PMP-100"
    assert moved["qty"] == "60"
    assert sync.plan_change(shop.db, user(shop.admin), product_code="  ", qty_delta=Decimal("5"))["qty"] == "65"


def test_the_plan_change_event_names_the_open_orders_when_it_cannot_change_one(shop: Shop) -> None:
    shop.sync()
    with pytest.raises(sync.ErpError, match="there is no open production order for PMP-200") as refused:
        sync.plan_change(shop.db, user(shop.admin), product_code="PMP-200", qty_delta=Decimal("5"))
    assert "MO-9001 (PMP-100)" in str(refused.value)
    shop.db.execute(text("update production_order set status = 'cancelled'"))
    shop.db.commit()
    with pytest.raises(sync.ErpError, match="the plan has no open production order to change"):
        sync.plan_change(shop.db, user(shop.admin), qty_delta=Decimal("5"))


def test_a_retry_pulls_again_only_what_was_left_out(shop: Shop) -> None:
    _write(shop.folder, stock=[*STOCK, BAD_STOCK])
    first = shop.sync()
    assert first["entities"]["stock"]["counts"]["rejected"] == 1
    _write(shop.folder)  # the ERP is fixed
    second = sync.retry(shop.db, user(shop.admin), first["run_id"])
    assert second["run_id"] != first["run_id"]
    assert set(second["entities"]) == {"stock"}
    assert second["entities"]["stock"]["counts"] == {
        "loaded": 0,
        "updated": 0,
        "rejected": 0,
        "ignored": 0,
        "unchanged": 2,
    }
    with pytest.raises(sync.ErpError, match="nothing to retry"):
        sync.retry(shop.db, user(shop.admin), second["run_id"])


def test_a_retry_pulls_every_row_of_the_entity_not_only_the_refused_one(shop: Shop) -> None:
    _write(shop.folder, stock=[*STOCK, BAD_STOCK])
    first = shop.sync()
    assert first["entities"]["stock"]["counts"]["rejected"] == 1
    # the ERP is fixed, and one row it had already sent has changed: a retry reads the whole stock file
    _write(shop.folder, stock=[{**STOCK[0], "qty": "90.0000"}, STOCK[1]])
    again = sync.retry(shop.db, user(shop.admin), first["run_id"])
    rows = {r["key"]: r for r in shop.records(again["run_id"])}
    assert {key: row["outcome"] for key, row in rows.items()} == {"RM-06@PLT": "updated", "RM-07@PLT": "unchanged"}
    assert "90" in rows["RM-06@PLT"]["reason"]  # a row the first run already took in was read again
    assert rows["RM-07@PLT"]["reason"] == "the shelf already agrees"  # and one that did not change says so


def test_an_order_the_erp_sends_is_written_as_an_acknowledged_order(shop: Shop) -> None:
    shop.taxed()
    _write(shop.folder, pos=OPEN_POS)
    result = shop.sync(entities=["open_po"])
    assert result["entities"]["open_po"]["counts"] == {
        "loaded": 1,
        "updated": 0,
        "rejected": 0,
        "ignored": 0,
        "unchanged": 0,
    }
    order = shop.db.execute(
        text(
            "select status, supplier_code, ship_to_location, sent_at is not null, acknowledged_at is not null, "
            "taxable, cgst, sgst, igst, total, ack_note from po where no = 'PO-9001'"
        )
    ).one()
    assert [order[0], order[1], order[2]] == ["acknowledged", "SUP-001", "PLT"]
    assert order[3] is True and order[4] is True  # it went to the supplier, who said yes
    assert [str(v) for v in order[5:9]] == ["3800.00", "342.00", "342.00", "0.00"]
    assert str(order[9]) == "4484.00"
    assert "ERP" in str(order[10])
    line = shop.db.execute(
        text(
            "select item_code, qty, uom, base_qty, unit_price, gst_rate, promised_date, status, source, source_ref "
            "from po_line where po_no = 'PO-9001'"
        )
    ).one()
    assert [str(v) for v in line] == [
        "RM-06",
        "100.0000",
        "NOS",
        "100.0000",
        "38.0000",
        "18.00",
        "2026-12-01",
        "open",
        "direct",
        "erp:simulated",
    ]
    # the order has its version, so its document and history read like any other order's
    assert shop.db.execute(text("select count(*) from po_version where po_no = 'PO-9001'")).scalar() == 1
    assert shop.db.execute(text("select count(*) from audit_event where action = 'erp.open_order'")).scalar() == 1


def test_a_second_sync_does_not_duplicate_the_order(shop: Shop) -> None:
    shop.taxed()
    _write(shop.folder, pos=OPEN_POS)
    shop.sync(entities=["open_po"])
    again = shop.sync(entities=["open_po"])
    assert again["entities"]["open_po"]["counts"] == {
        "loaded": 0,
        "updated": 0,
        "rejected": 0,
        "ignored": 0,
        "unchanged": 1,
    }
    assert shop.db.execute(text("select count(*) from po")).scalar() == 1
    assert shop.db.execute(text("select count(*) from po_line")).scalar() == 1
    assert str(shop.db.execute(text("select total from po")).scalar()) == "4484.00"
    reason = shop.records(again["run_id"])[0]["reason"]
    assert "already here" in reason


def test_an_order_naming_an_unknown_supplier_or_item_is_rejected_with_its_reason(shop: Shop) -> None:
    shop.taxed()
    _write(shop.folder, pos=[BAD_SUPPLIER_PO, BAD_ITEM_PO])
    result = shop.sync(entities=["open_po"])
    assert result["entities"]["open_po"]["counts"] == {
        "loaded": 0,
        "updated": 0,
        "rejected": 2,
        "ignored": 0,
        "unchanged": 0,
    }
    reasons = {r["key"]: r["reason"] for r in shop.records(result["run_id"]) if r["outcome"] == "rejected"}
    assert reasons["PO-9002"] == "there is no supplier SUP-999"
    assert reasons["PO-9003"] == "RM-NOPE is not an item"
    assert shop.db.execute(text("select count(*) from po")).scalar() == 0
    assert shop.db.execute(text("select count(*) from po_line")).scalar() == 0


def test_the_mrp_read_of_incoming_sees_the_order_that_arrives_in_time(shop: Shop) -> None:
    shop.taxed()
    in_time = {**OPEN_POS[0], "po_no": "PO-CKN-2627-00051", "item_code": "RM-06", "qty": "100",
               "promised_date": "2026-12-01"}  # fmt: skip
    too_late = {**OPEN_POS[0], "po_no": "PO-CKN-2627-00052", "item_code": "RM-07", "qty": "30",
                "price": "12.5000", "promised_date": "2026-12-20"}  # fmt: skip
    _write(shop.folder, pos=[in_time, too_late])
    assert shop.sync(entities=["open_po"])["entities"]["open_po"]["counts"]["loaded"] == 2
    # the reader MRP itself uses: an acknowledged line, promised, at the place
    incoming = mrp_service._supply(shop.db, "PLT", date(2026, 12, 1))  # noqa: SLF001 - the netting's own read
    found = sorted((i.item, i.promised, str(i.qty)) for i in incoming)
    assert found == [("RM-06", date(2026, 12, 1), "100.0000"), ("RM-07", date(2026, 12, 20), "30.0000")]
    # an item needed on 10 December counts the 100 bearings and not the seals promised after it
    need = date(2026, 12, 10)
    by_item = {
        item: sum((i.qty for i in incoming if i.item == item and i.promised <= need), Decimal(0))
        for item in ("RM-06", "RM-07")
    }
    assert by_item == {"RM-06": Decimal("100"), "RM-07": Decimal("0")}


def test_the_endpoints_the_screens_call_need_the_erp_permission(shop: Shop) -> None:
    buyer = users.create_user(shop.slug, f"buyer{uuid.uuid4().hex[:6]}@example.com", PASSWORD, "Buyer", "Buyer")
    assert client.get("/api/erp/connections", headers=shop.headers(buyer, "Buyer")).status_code == 403
    admin = shop.headers(shop.admin, "Admin")
    listed = client.get("/api/erp/connections", headers=admin)
    assert listed.status_code == 200
    assert [c["id"] for c in listed.json()] == [shop.connection]
    assert listed.json()[0]["simulated"] is True
    tested = client.post(f"/api/erp/connections/{shop.connection}/test", headers=admin).json()
    assert tested["ok"] is True and tested["system"] == "ERP (simulated)"
    synced = client.post("/api/erp/sync", json={}, headers=admin)
    assert synced.status_code == 200
    assert synced.json()["entities"]["item_master"]["counts"] == {
        "loaded": 4,
        "updated": 0,
        "rejected": 0,
        "ignored": 0,
        "unchanged": 0,
    }
    run_id = synced.json()["run_id"]
    detail = client.get(f"/api/erp/runs/{run_id}", headers=admin).json()
    assert len(detail["records"]) == 10
    assert client.get("/api/erp/runs", headers=admin).json()[0]["id"] == run_id
    moved = client.post(
        "/api/erp/events/plan-change", json={"product_code": "PMP-100", "qty_delta": "10"}, headers=admin
    ).json()
    assert moved["qty"] == "60"
    no_product = client.post("/api/erp/events/plan-change", json={"qty_delta": "5"}, headers=admin)
    assert no_product.status_code == 200 and no_product.json()["order_no"] == "MO-9001"
    assert client.post("/api/erp/sync", json={"entities": ["nonsense"]}, headers=admin).status_code == 422


def test_rejected_writer_results_leave_freshness_at_the_last_success(
    shop: Shop,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from p2p.erp import freshness

    # Given an initial complete stock export and a valid new row
    shop.sync(entities=["item_master", "stock"])
    before = freshness.state(shop.db, "stock", connection_id=shop.connection)
    _write(shop.folder, stock=[{**STOCK[0], "qty": "86"}])

    # When the audited business writer raises independently of file parsing
    def broken(*args: Any, **kwargs: Any) -> None:
        raise RuntimeError("simulated writer failure")

    monkeypatch.setattr(sync.stock_service, "post_count", broken)
    run = shop.sync(entities=["stock", "production_plan"])

    # Then the plan still loads and the failed feed cannot advance its watermark
    assert run["status"] == "partial"
    assert run["entities"]["stock"]["status"] == "failed"
    assert run["entities"]["production_plan"]["status"] == "complete"
    assert run["records"][0]["reason"] == "simulated writer failure"
    assert freshness.state(shop.db, "stock", connection_id=shop.connection).last_synced_at == before.last_synced_at


def test_supplier_description_loads_but_platform_controlled_fields_are_refused(shop: Shop) -> None:
    # Given a supplier export attempting activation and a bank change
    path = shop.folder / "erp" / "supplier.csv"
    path.write_text(
        "code,legal_name,status,bank_account_no\nSUP-NEW,Synthetic Components,active,000000000\n",
        encoding="utf-8",
    )

    # When the refused feed is retried without its protected fields
    run = shop.sync(entities=["supplier_master"])
    path.write_text("code,legal_name\nSUP-NEW,Synthetic Components\n", encoding="utf-8")
    retried = sync.retry(shop.db, user(shop.admin), run["id"])

    # Then the supplier stays a draft and the retry reports the accepted fields as unchanged
    assert run["status"] == "partial"
    record = run["records"][0]
    assert record["key"] == "SUP-NEW" and record["row_no"] == 1
    assert set(record["refusals"]) == {"status", "bank_account_no"}
    assert shop.db.execute(text("select status from supplier where code = 'SUP-NEW'")).scalar() == "draft"
    assert retried["status"] == "complete"
    assert retried["counts"]["unchanged"] == 1


def test_erp_request_changes_and_cancels_using_the_original_natural_key(shop: Shop) -> None:
    # Given a valid item conversion and a gross requisition
    shop.sync(entities=["item_master"])
    folder = shop.folder / "erp"
    (folder / "item_uom_conversion.csv").write_text(
        "item_code,from_uom,to_uom,factor\nRM-06,BOX,NOS,10\n", encoding="utf-8"
    )
    path = folder / "erp_pr.csv"
    columns = "pr_no,line_no,item_code,qty,unit,need_by,location_code,basis,status\n"

    def send(quantity: str, status: str) -> dict[str, Any]:
        path.write_text(columns + f"ERP-PR-5,1,RM-06,{quantity},BOX,2026-12-01,PLT,gross,{status}\n", encoding="utf-8")
        return shop.sync(entities=["unit_conversions", "erp_purchase_requests"])

    # When the same request arrives with a new quantity, then with a cancellation
    first = send("2", "open")
    changed = send("3", "open")
    cancelled = send("3", "cancelled")
    repeated = shop.sync(entities=["erp_purchase_requests"])

    # Then the same requirement remains, with no second application of the cancellation
    assert first["entities"]["erp_purchase_requests"]["counts"]["loaded"] == 1
    assert changed["counts"]["updated"] == cancelled["counts"]["updated"] == 1
    assert repeated["counts"]["unchanged"] == 1
    assert {run["records"][-1]["key"] for run in (first, changed, cancelled, repeated)} == {"ERP-PR-5/1"}
    row = shop.db.execute(
        text("select status, base_qty from material_requirement where source_doc_no = 'ERP-PR-5'")
    ).one()
    assert row[0] == "cancelled" and row[1] == Decimal("30")
