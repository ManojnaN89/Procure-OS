"""Postgres checks for the Step 5 writers used by the Odoo connector."""

from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest
from sqlalchemy import text
from test_erp_connectors import Shop
from test_erp_connectors import shop as shop

from p2p.agents import autopilot
from p2p.config import get_settings
from p2p.erp import sync
from p2p.erp.base import PullResult
from p2p.erp.odoo import OdooErp

NOW = datetime(2026, 11, 6, 9, tzinfo=UTC)
CONFIG = {"driver": "odoo", "url": "http://127.0.0.1:8069", "database": "p2p_odoo", "company_id": 1}
ITEM = {
    "code": "OD-01",
    "external_key": "product-9",
    "name": "Odoo casting",
    "category_code": "RAW",
    "kind": "goods",
    "base_uom": "NOS",
    "purchase_uom": "NOS",
}
ORDER_LINE = {
    "po_no": "P00018",
    "source_line": 83,
    "item_code": "OD-01",
    "supplier_code": "SUP-001",
    "location_code": "PLT-CKN",
    "qty": "5",
    "ordered_qty": "5",
    "received_qty": "0",
    "uom": "NOS",
    "price": "125.00",
    "promised_date": "2026-11-12",
    "status": "acknowledged",
}


@pytest.fixture
def odoo(shop: Shop, monkeypatch):
    settings = get_settings()
    for key, value in {
        "odoo_url": CONFIG["url"],
        "odoo_database": CONFIG["database"],
        "odoo_company_id": "1",
        "odoo_tenant": shop.slug,
        "odoo_api_key": "mock transport only",
    }.items():
        monkeypatch.setattr(settings, key, value)
    shop.connect("api", **CONFIG)
    pulls = {}
    seen = []

    def pull(self, entity, cursor):
        seen.append((entity, cursor))
        return pulls.get(entity, PullResult(entity, cursor=f"{entity}-empty"))

    monkeypatch.setattr(OdooErp, "pull_since", pull)
    return pulls, seen


def test_given_partial_run_when_retried_then_only_accepted_feeds_resume_and_refresh(shop, odoo):
    # Given a complete item feed and a failed stock feed in the same company run
    pulls, seen = odoo
    pulls["item_master"] = PullResult("item_master", [ITEM], cursor="items-1")
    pulls["stock"] = PullResult("stock", status="failed", note="page two timed out", cursor="invalid")
    run = shop.sync(entities=["item_master", "stock"], now=NOW)
    assert run["status"] == "partial"
    assert run["entities"]["item_master"]["cursor_accepted"]
    assert not run["entities"]["stock"]["cursor_accepted"]

    # When the reader retries with a clean empty live delta
    pulls["item_master"] = PullResult("item_master", cursor="items-2")
    pulls["stock"] = PullResult("stock", cursor="stock-1")
    later = NOW + timedelta(hours=1)
    result = shop.sync(entities=["item_master", "stock"], now=later)

    # Then only the clean cursor was reused and a complete empty feed advances freshness
    assert seen[-2:] == [("item_master", "items-1"), ("stock", None)]
    assert result["status"] == "complete"
    assert result["entities"]["item_master"]["last_synced_at"] == later.isoformat()
    assert sync.connections(shop.db)[0]["display_system"] == "Odoo"


def test_given_refused_field_or_older_snapshot_when_syncing_then_checkpoint_stays_at_last_accepted(shop, odoo):
    # Given a legitimate supplier row and an existing platform status
    pulls, seen = odoo
    pulls["supplier_master"] = PullResult("supplier_master", cursor="supplier-1")
    shop.sync(entities=["supplier_master"], now=NOW)
    before = shop.db.execute(text("select status from supplier where code = 'SUP-001'")).scalar_one()
    pulls["supplier_master"] = PullResult(
        "supplier_master",
        [{"code": "SUP-001", "legal_name": "Sahyadri Castings", "status": "blocked"}],
        cursor="refused",
    )

    # When the ERP proposes a protected field, then sends an older extract
    refused = shop.sync(entities=["supplier_master"], now=NOW + timedelta(hours=1))
    pulls["supplier_master"] = PullResult(
        "supplier_master",
        cursor="older",
        exported_at=NOW - timedelta(seconds=1),
    )
    older = shop.sync(entities=["supplier_master"], now=NOW + timedelta(hours=2))
    pulls["supplier_master"] = PullResult("supplier_master", cursor="corrected")
    shop.sync(entities=["supplier_master"], now=NOW + timedelta(hours=3))

    # Then the protected status and original cursor survive both unsuccessful observations
    assert not refused["entities"]["supplier_master"]["cursor_accepted"]
    assert not older["entities"]["supplier_master"]["cursor_accepted"]
    assert older["entities"]["supplier_master"]["last_synced_at"] == NOW.isoformat()
    assert seen[-3:] == [("supplier_master", "supplier-1")] * 3
    assert shop.db.execute(text("select status from supplier where code = 'SUP-001'")).scalar_one() == before


def test_given_expired_cursor_when_operator_rebaselines_then_the_same_source_bootstraps(shop, odoo):
    # Given an accepted revision
    pulls, seen = odoo
    pulls["stock"] = PullResult("stock", cursor="first")
    shop.sync(entities=["stock"], now=NOW)

    # When the audited existing provisioning service changes the baseline
    shop.connect("api", **CONFIG, baseline="source-rebuilt")
    pulls["stock"] = PullResult("stock", cursor="second")
    shop.sync(entities=["stock"], now=NOW + timedelta(hours=1))

    # Then the source's old checkpoint is no longer eligible
    assert seen == [("stock", None), ("stock", None)]


@pytest.mark.parametrize(
    ("mode", "required_feed_fails", "jobs_expected"),
    [
        ("local", False, 1),
        ("local", True, 0),
        ("erp", False, 0),
        ("off", False, 0),
    ],
)
def test_given_stage_routing_when_the_same_schedule_is_delivered_twice_then_jobs_are_gated(
    shop,
    odoo,
    monkeypatch,
    mode,
    required_feed_fails,
    jobs_expected,
):
    # Given the selected planning stage with its existing schedule and sync gate
    from p2p.erp import jobs
    from p2p.platform import tenants

    monkeypatch.setattr(autopilot, "stage_mode", lambda db, stage, day: mode if stage == "mrp" else "erp")
    pulls, seen = odoo
    if required_feed_fails:
        pulls["stock"] = PullResult("stock", status="failed", note="page two did not arrive")
    # When the same company schedule slot is delivered twice
    first = shop.sync(tenant=shop.slug, now=NOW, scheduled_for=NOW, trigger="scheduled")
    second = shop.sync(tenant=shop.slug, now=NOW, scheduled_for=NOW, trigger="scheduled")
    # Then one run owns the observations and only an eligible local mode can queue a local job
    assert first["id"] == second["id"]
    assert len(seen) == 24
    with tenants.control_engine().connect() as conn:
        assert (
            conn.execute(text("select count(*) from job where kind = :kind"), {"kind": jobs.MRP_JOB}).scalar()
            == jobs_expected
        )


def test_given_an_odoo_owned_order_when_cancelled_then_the_writer_ends_incoming_supply(shop, odoo):
    # Given an acknowledged foreign order with its original Odoo line ID
    pulls, _ = odoo
    pulls["item_master"] = PullResult("item_master", [ITEM], cursor="item")
    shop.sync(entities=["item_master"], now=NOW)
    shop.rates()
    row = ORDER_LINE
    pulls["open_po"] = PullResult("open_po", [row], cursor="open")
    assert shop.sync(entities=["open_po"], now=NOW)["status"] == "complete"

    # When Odoo explicitly cancels it rather than merely omitting its row
    pulls["open_po"] = PullResult("open_po", [{**row, "status": "cancelled"}], cursor="cancelled")
    result = shop.sync(entities=["open_po"], now=NOW + timedelta(hours=1))

    # Then the audited order writer ends supply without changing the ordered quantity
    assert result["entities"]["open_po"]["cursor_accepted"]
    assert shop.db.execute(text("select line_no, qty, status from po_line where po_no = 'P00018'")).one() == (
        83,
        Decimal("5"),
        "cancelled",
    )


def test_given_a_fully_received_odoo_order_when_receipt_is_retried_and_reversed_then_supply_is_counted_once(shop, odoo):
    # Given a foreign order and a receipt for its original Odoo source line
    pulls, _ = odoo
    pulls["item_master"] = PullResult("item_master", [ITEM], cursor="item")
    shop.sync(entities=["item_master"], now=NOW)
    shop.rates()
    pulls["open_po"] = PullResult("open_po", [ORDER_LINE], cursor="open")
    assert shop.sync(entities=["open_po"], now=NOW)["status"] == "complete"
    receipt = {
        "erp_receipt_no": "CKN/IN/00018",
        "erp_line": "91",
        "po_no": "P00018",
        "po_line_no": 83,
        "received_on": "2026-11-06",
        "qty_received": "5",
    }
    pulls["goods_receipts"] = PullResult("goods_receipts", [receipt], cursor="received")
    pulls["open_po"] = PullResult(
        "open_po",
        [{**ORDER_LINE, "qty": "0", "received_qty": "5", "status": "closed"}],
        cursor="closed",
    )

    # When the receipt is delivered and the source terminal row is retried
    shop.sync(entities=["open_po", "goods_receipts"], now=NOW)
    retry = shop.sync(entities=["open_po", "goods_receipts"], now=NOW)

    # Then the remaining-supply checkpoint advances without subtracting the same receipt twice
    quantity = text("select received_qty from po_line where po_no = 'P00018' and line_no = 83")
    assert retry["entities"]["open_po"]["cursor_accepted"]
    assert retry["entities"]["goods_receipts"]["counts"]["unchanged"] == 1
    assert shop.db.execute(quantity).scalar_one() == Decimal("5")

    # When Odoo sends a complete reversal of the receipt
    reversal = {**receipt, "erp_receipt_no": "CKN/RET/00018", "erp_line": "92", "reverses": "CKN/IN/00018"}
    pulls["goods_receipts"] = PullResult("goods_receipts", [reversal], cursor="reversed")
    assert shop.sync(entities=["goods_receipts"], now=NOW)["status"] == "complete"
    # Then the audited ERP receipt path restores the original remaining quantity
    assert shop.db.execute(quantity).scalar_one() == Decimal("0")
