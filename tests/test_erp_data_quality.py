"""ERP data quality (WP12): identity, who owns a field, freshness, units, and a document posted out.

Given a company with its masters and a tiny folder standing in for its ERP, when the ERP sends the same thing under its
own key twice, a field the platform owns, a quantity in another unit and a document to take back, then the row is the
same row every time, the platform's field is kept, the unit either converts or is refused with the reason that names it,
and the document is posted once with the ERP's own number — and a posting that cannot go waits, then leaves a case.
"""

import csv
import json
import uuid
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text
from test_erp_sync import BOM, ITEMS, OPEN_POS, PLAN, STOCK, Shop

from p2p.erp import external_ref, freshness, outbound, ownership, sync, uom
from p2p.erp.base import Document, PostingUnsupported
from p2p.erp.rest import RestErp
from p2p.formulas.calendar import business_now
from p2p.main import app
from p2p.orders import autopilot_release, versions
from p2p.platform import routing, users
from p2p.platform.sod import user

client = TestClient(app)
PASSWORD = "correct horse battery"
COLUMNS = {
    "items.csv": (
        "code,name,description,category_code,kind,base_uom,purchase_uom,moq,standard_price,default_lead_days,"
        "make_or_buy,lot_size_min,low_level_code"
    ),
    "bom.csv": "parent_item_code,version,effective_from,status,line_no,component_item_code,qty_per,uom,scrap_pct",
    "stock_on_hand.csv": "item_code,location_code,qty",
    "open_pos.csv": "po_no,supplier_code,location_code,item_code,qty,uom,price,promised_date,status",
    "production_plan.csv": "order_no,product_code,qty,need_by,location_code,reason",
}


def _files(
    folder: Path,
    *,
    items: list[dict[str, Any]] | None = None,
    stock: list[dict[str, Any]] | None = None,
    pos: list[dict[str, Any]] | None = None,
    columns: dict[str, str] | None = None,
) -> Path:
    """The five files the simulated ERP reads, with this test's own columns for a file that carries an extra one."""
    erp = Path(folder) / "erp"
    erp.mkdir(parents=True, exist_ok=True)
    written = {
        "items.csv": items if items is not None else ITEMS,
        "bom.csv": BOM,
        "stock_on_hand.csv": stock if stock is not None else STOCK,
        "open_pos.csv": pos if pos is not None else [],
        "production_plan.csv": PLAN,
    }
    for name, rows in written.items():
        fields = (columns or {}).get(name, COLUMNS[name]).split(",")
        fields += sorted({k for row in rows for k in row} - set(fields))  # a column this test adds (external_key, uom)
        with (erp / name).open("w", encoding="utf-8", newline="") as f:
            writer = csv.DictWriter(f, fieldnames=fields)
            writer.writeheader()
            writer.writerows(rows)
    return Path(folder)


@pytest.fixture
def shop(control_db: str, tmp_path: Path) -> Iterator[Shop]:
    made = Shop(tmp_path)
    yield made
    made.db.close()
    routing.clear_engine_cache()


def _one_item(shop: Shop, code: str) -> dict[str, Any]:
    return dict(shop.db.execute(text("select * from item where code = :c"), {"c": code}).mappings().one())


# ---- identity (WP12 12.1) ----------------------------------------------------------------------------------------


def test_the_erps_own_key_is_the_same_item_every_time(shop: Shop) -> None:
    first = {**ITEMS[2], "external_key": "K-100"}  # RM-06, under the client's own key
    other = {**ITEMS[3], "external_key": "K-101"}  # RM-07
    _files(shop.folder, items=[first, other])
    assert shop.sync(entities=["item_master"])["counts"]["item_master"]["loaded"] == 2
    assert [(r.system, r.external_key) for r in external_ref.of(shop.db, "item", "RM-06")] == [
        ("erp:simulated", "K-100")
    ]
    # the same key with a new name is the same item, renamed
    _files(shop.folder, items=[{**first, "name": "Bearing 6206, sealed"}, other])
    again = shop.sync(entities=["item_master"])
    assert again["counts"]["item_master"] == {"loaded": 0, "updated": 2, "rejected": 0}
    assert shop.db.execute(text("select count(*) from item")).scalar() == 2
    assert _one_item(shop, "RM-06")["name"] == "Bearing 6206, sealed"

    # an item code the ERP has never sent, under a key we know, is the row that key names: no second item
    _files(shop.folder, items=[{**first, "code": "SAP-9999"}, other])
    moved = shop.sync(entities=["item_master"])
    assert moved["counts"]["item_master"] == {"loaded": 0, "updated": 2, "rejected": 0}
    assert shop.db.execute(text("select count(*) from item")).scalar() == 2

    # another item's data sent under that key is a duplicate, and the row says which two met
    _files(shop.folder, items=[{**ITEMS[3], "external_key": "K-100"}])
    clash = shop.sync(entities=["item_master"])
    assert clash["counts"]["item_master"] == {"loaded": 0, "updated": 0, "rejected": 1}
    reason = sync.run_detail(shop.db, clash["run_id"])["records"][0]["reason"]
    assert "the ERP's item key K-100 is RM-06 here; this row calls it RM-07" in reason
    assert shop.db.execute(text("select count(*) from item")).scalar() == 2

    # a new key with the name of an item we already have is taken in, and says it may be the same thing
    _files(shop.folder, items=[{**ITEMS[2], "code": "RM-06B", "external_key": "K-200"}])
    looks_new = shop.sync(entities=["item_master"])
    assert looks_new["counts"]["item_master"]["loaded"] == 1
    note = sync.run_detail(shop.db, looks_new["run_id"])["records"][-1]["reason"]
    assert "the name matches RM-06: check they are not the same item" in note
    assert shop.db.execute(text("select count(*) from item")).scalar() == 3


def test_a_new_key_with_the_name_an_item_was_renamed_to_may_be_the_same_item(shop: Shop) -> None:
    first = {**ITEMS[2], "external_key": "K-100"}
    _files(shop.folder, items=[first])
    shop.sync(entities=["item_master"])
    renamed = "Bearing 6206, sealed"
    _files(shop.folder, items=[{**first, "name": renamed}])
    shop.sync(entities=["item_master"])
    # the item is called by its new name now: a new key arriving with that name may be the same thing
    _files(shop.folder, items=[{**ITEMS[2], "name": renamed, "code": "RM-06B", "external_key": "K-200"}])
    looks_new = shop.sync(entities=["item_master"])
    assert looks_new["counts"]["item_master"]["loaded"] == 1
    note = sync.run_detail(shop.db, looks_new["run_id"])["records"][-1]["reason"]
    assert "the name matches RM-06: check they are not the same item" in note


def test_the_erps_number_for_a_document_we_posted_is_our_order(shop: Shop) -> None:
    shop.taxed()
    _files(shop.folder, pos=OPEN_POS)
    shop.sync(entities=["open_po"])
    external_ref.remember(
        shop.db,
        user(shop.admin),
        entity="po",
        system="erp:simulated",
        external_key="4500000001",
        internal_id="PO-9001",
        label="PO-9001",
    )
    shop.db.commit()
    # the ERP sends the order back under the number it gave it: it is the order we already have, not a second one
    _files(shop.folder, pos=[{**OPEN_POS[0], "po_no": "4500000001"}])
    back = shop.sync(entities=["open_po"])
    assert back["counts"]["open_po"] == {"loaded": 0, "updated": 1, "rejected": 0}
    assert shop.db.execute(text("select count(*) from po")).scalar() == 1


# ---- who owns a field (WP12 12.2) --------------------------------------------------------------------------------


def test_the_erp_does_not_overwrite_a_field_the_platform_owns(shop: Shop) -> None:
    ownership.set_owner(
        shop.db,
        user(shop.admin),
        "item",
        "standard_price",
        "platform",
        reason="the buyer negotiates the price",
    )
    assert shop.db.execute(text("select count(*) from audit_event where action = 'erp.field_owner'")).scalar() == 1
    _files(shop.folder, items=[{**ITEMS[2], "standard_price": "38.0000"}])
    shop.sync(entities=["item_master"])
    assert Decimal(_one_item(shop, "RM-06")["standard_price"]) == Decimal(38)

    _files(shop.folder, items=[{**ITEMS[2], "standard_price": "41.5000"}])
    kept = shop.sync(entities=["item_master"])
    assert Decimal(_one_item(shop, "RM-06")["standard_price"]) == Decimal(38)
    note = sync.run_detail(shop.db, kept["run_id"])["records"][0]["reason"]
    assert note == "kept the platform's own standard_price"

    # given back to the ERP, the next sync writes it
    ownership.set_owner(
        shop.db,
        user(shop.admin),
        "item",
        "standard_price",
        "erp",
        reason="the ERP prices it again",
    )
    shop.sync(entities=["item_master"])
    assert Decimal(_one_item(shop, "RM-06")["standard_price"]) == Decimal("41.5")


def test_a_person_cannot_change_a_field_the_erp_keeps(shop: Shop) -> None:
    with pytest.raises(ownership.OwnershipError, match="name, standard_price are kept by the ERP"):
        ownership.refuse_edit(
            shop.db,
            "item",
            {"name": "x", "standard_price": "1.00", "hsn_sac": "848210"},
        )
    ownership.refuse_edit(shop.db, "item", {"hsn_sac": "848210"})  # the platform's own: no refusal
    with pytest.raises(ownership.OwnershipError, match="^moq is kept by the ERP: change it in the ERP"):
        ownership.refuse_edit(shop.db, "item", {"moq": "10"})
    # the matrix cannot give the ERP a field its own file never carries: that row would change nothing
    with pytest.raises(ownership.OwnershipError, match="does not carry item.hsn_sac"):
        ownership.set_owner(shop.db, user(shop.admin), "item", "hsn_sac", "erp", reason="no")


# ---- freshness (WP12 12.3) ---------------------------------------------------------------------------------------


# ---- the demo's own names, out of the product (G14) --------------------------------------------------------------


def test_no_company_name_sits_in_the_products_own_defaults(shop: Shop) -> None:
    """A connection nobody named is not called after a demo company; the demo's own name comes from its profile."""
    from p2p.erp import simulated
    from p2p.platform import demo

    row = shop.db.execute(
        text("select name, system from erp_connection where id = :i"),
        {"i": shop.connection},
    ).one()
    assert [str(v) for v in row] == ["ERP", "ERP (simulated)"]
    apex = demo.company("apex")
    assert (apex.erp_name, apex.erp_system) == (
        "Apex Pumps ERP",
        "SAP S/4HANA (simulated)",
    )
    for module in (sync, simulated):
        source = Path(str(module.__file__)).read_text(encoding="utf-8")
        assert "Apex Pumps" not in source and "SAP S/4HANA" not in source


def test_stale_erp_data_pauses_the_automatic_steps(shop: Shop) -> None:
    connection_id = shop.connection
    freshness.set_threshold(
        shop.db, user(shop.admin), "stock", 24, reason="stock is due daily", connection_id=connection_id
    )
    shop.sync()
    stock = freshness.state(shop.db, "stock")
    assert stock.last_synced_at is not None and not stock.stale
    assert freshness.paused(shop.db, ("stock",)) is None
    assert freshness.state(shop.db, "open_po").last_synced_at is not None  # an empty file is still "as of now"

    shop.db.execute(
        text(
            "update erp_sync_observation set last_synced_at = :exported_at "
            "where connection_id = :connection and entity = 'stock'"
        ),
        {"connection": connection_id, "exported_at": business_now() - timedelta(hours=40)},
    )
    shop.db.commit()
    late = freshness.state(shop.db, "stock")
    assert late.stale and Decimal(str(late.hours_old)) > Decimal(39)
    message = freshness.paused(shop.db, ("stock",))
    assert message is not None and message.startswith("the ERP data is stale: stock on hand last came from the ERP 40")
    assert "past the 24 hours this company allows" in message

    # the threshold is the company's own, and a value that is not a positive number of hours is refused
    freshness.set_threshold(
        shop.db,
        user(shop.admin),
        "stock",
        48,
        reason="allow two days between stock exports",
        connection_id=connection_id,
    )
    assert freshness.paused(shop.db, ("stock",)) is None
    with pytest.raises(freshness.FreshnessError, match="above zero"):
        freshness.set_threshold(shop.db, user(shop.admin), "stock", 0, reason="no")
    with pytest.raises(freshness.FreshnessError, match="there is no nonsense"):
        freshness.set_threshold(shop.db, user(shop.admin), "nonsense", 4, reason="no")
    assert shop.db.execute(text("select count(*) from audit_event where action = 'erp.freshness'")).scalar() == 2

    # an entity that never came from the ERP is not tracked, so it never pauses anything
    shop.db.execute(
        text("delete from erp_sync_observation where connection_id = :connection and entity = 'open_po'"),
        {"connection": connection_id},
    )
    shop.db.commit()
    assert freshness.state(shop.db, "open_po").stale is False
    assert freshness.paused(shop.db, ("open_po",)) is None


# ---- units (WP12 12.4) -------------------------------------------------------------------------------------------


def test_a_quantity_in_another_unit_converts_or_says_what_is_missing(
    shop: Shop,
) -> None:
    shop.sync(entities=["item_master"])
    stock_columns = {"stock_on_hand.csv": "item_code,location_code,qty,uom"}
    row = {"item_code": "RM-07", "location_code": "PLT", "qty": "2.5", "uom": "LTR"}
    _files(shop.folder, items=ITEMS, stock=[row], columns=stock_columns)
    refused = shop.sync(entities=["stock"])
    assert refused["counts"]["stock"] == {"loaded": 0, "updated": 0, "rejected": 1}
    reason = sync.run_detail(shop.db, refused["run_id"])["records"][0]["reason"]
    assert (
        reason
        == "RM-07 is kept in NOS and the ERP sends LTR: give the conversion (how many NOS one LTR is) and the row is taken"
    )

    uom.add(shop.db, user(shop.admin), "RM-07", "LTR", "NOS", Decimal(4))
    took = shop.sync(entities=["stock"])
    assert took["counts"]["stock"] == {"loaded": 0, "updated": 1, "rejected": 0}
    on_hand = shop.db.execute(
        text("select on_hand from stock_level where item_code = 'RM-07' and location_code = 'PLT'")
    ).scalar()
    assert Decimal(on_hand) == Decimal("10.0000")


def test_an_order_line_in_a_box_of_twenty_keeps_our_own_quantity(shop: Shop) -> None:
    shop.taxed()
    uom.add(shop.db, user(shop.admin), "RM-06", "BOX", "NOS", 20)
    assert uom.convert(shop.db, "RM-06", Decimal(3), "BOX", "NOS") == Decimal("60.0000")
    assert uom.factor(shop.db, "RM-06", "NOS", "BOX") == Decimal("0.05")  # the inverse works from the same row
    _files(shop.folder, pos=[{**OPEN_POS[0], "qty": "3", "uom": "BOX"}])
    assert shop.sync(entities=["open_po"])["counts"]["open_po"] == {
        "loaded": 1,
        "updated": 0,
        "rejected": 0,
    }
    line = shop.db.execute(text("select qty, uom, base_qty, taxable from po_line where po_no = 'PO-9001'")).one()
    assert [str(line[0]), line[1], str(line[2])] == ["3.0000", "BOX", "60.0000"]
    assert str(line[3]) == "114.00"  # three boxes at the price the ERP sent, not sixty pieces
    with pytest.raises(uom.UomError, match="must be above zero"):
        uom.add(shop.db, user(shop.admin), "RM-06", "BOX", "NOS", 0)


# ---- posting out (WP12 12.5) -------------------------------------------------------------------------------------


def _posted_in_the_erp(shop: Shop) -> list[dict[str, Any]]:
    path = Path(shop.folder) / "erp" / "posted.json"
    return json.loads(path.read_text(encoding="utf-8")) if path.is_file() else []


def test_a_document_is_posted_once_and_only_with_the_erps_number(shop: Shop) -> None:
    shop.taxed()
    _files(shop.folder, pos=OPEN_POS)
    shop.sync(entities=["open_po"])
    first = outbound.submit(shop.db, user(shop.admin), "PO-9001", tenant=shop.slug)
    assert first["status"] == "posted" and first["erp_document_no"] == "4500000001"
    again = outbound.submit(shop.db, user(shop.admin), "PO-9001", tenant=shop.slug)
    assert again["id"] == first["id"] and again["erp_document_no"] == "4500000001"
    assert len(_posted_in_the_erp(shop)) == 1  # the ERP holds one document, not two
    assert len(external_ref.of(shop.db, "po", "PO-9001")) == 2  # its own number here and the ERP's there
    assert shop.db.execute(text("select count(*) from audit_event where action = 'erp.posted'")).scalar() == 1

    shop.db.execute(text("update po set version = 2 where no = 'PO-9001'"))
    versions.record(shop.db, "PO-9001", made_by="user:test", reason="a revision")
    shop.db.commit()
    second = outbound.submit(shop.db, user(shop.admin), "PO-9001", version=2, tenant=shop.slug)
    assert second["erp_document_no"] == "4500000002" and second["id"] != first["id"]
    assert len(_posted_in_the_erp(shop)) == 2

    shop.db.execute(
        text(
            "insert into po (no, supplier_code, ship_to_location, status) "
            "values ('PO-DRAFT', 'SUP-001', 'PLT', 'draft')"
        )
    )
    shop.db.commit()
    with pytest.raises(outbound.PostingError, match="only an approved order is posted"):
        outbound.submit(shop.db, user(shop.admin), "PO-DRAFT", tenant=shop.slug)


def test_replayed_posting_attaches_to_the_release_and_claims_only_when_sent(shop: Shop) -> None:
    shop.taxed()
    _files(shop.folder, pos=OPEN_POS)
    shop.sync(entities=["open_po"])
    now = business_now()
    shop.db.execute(
        text("""
            insert into autopilot_po_release
                (po_no, version, case_keys, basis, policy_revision, drafted_at, available_at, state)
            values ('PO-9001', 1, '{}', '{}', 1, :now, :now, 'held')
        """),
        {"now": now},
    )
    posting_id = shop.db.execute(
        text("""
            insert into erp_posting (connection_id, entity, document_no, version, idempotency_key, status, system)
            select id, 'po', 'PO-9001', 1, :key, 'pending', :system from erp_connection returning id
        """),
        {"key": outbound.key_of("PO-9001", 1), "system": outbound.external_system(outbound._connection(shop.db))},
    ).scalar_one()
    autopilot_release.associate(shop.db, "erp", str(posting_id), ["request:legacy"])
    shop.db.commit()

    with pytest.raises(outbound.PostingError, match="release does not permit"):
        outbound.submit(shop.db, user(shop.admin), "PO-9001", tenant=shop.slug, now=now)
    shop.db.execute(text("update autopilot_po_release set state = 'sent' where po_no = 'PO-9001'"))
    shop.db.commit()

    pending = outbound.submit(shop.db, user(shop.admin), "PO-9001", tenant=shop.slug, now=now)
    assert pending["id"] == posting_id and pending["attempts"] == 0
    linked = autopilot_release.intent(shop.db, "erp", str(posting_id))
    assert linked and (linked["po_no"], linked["version"], linked["claimed_at"]) == ("PO-9001", 1, None)
    assert _posted_in_the_erp(shop) == []

    posted = outbound.attempt(shop.db, user(shop.admin), posting_id, tenant=shop.slug, now=now)
    assert posted["status"] == "posted"
    assert outbound.submit(shop.db, user(shop.admin), "PO-9001", tenant=shop.slug, now=now) == posted
    assert len(_posted_in_the_erp(shop)) == 1
    assert (
        shop.db.execute(text("select count(*) from audit_event where action = 'autopilot.outbound_claim'")).scalar()
        == 1
    )


def test_a_posting_that_cannot_go_waits_longer_then_leaves_a_case(shop: Shop) -> None:
    shop.taxed()
    _files(shop.folder, pos=OPEN_POS)
    shop.sync(entities=["open_po"])
    # a folder drop only carries the ERP's exports out: a document cannot go back through it
    sync.set_connection(
        shop.db,
        user(shop.admin),
        tenant=shop.slug,
        kind="sftp",
        config={"folder": str(shop.folder)},
    )
    start = datetime.now(UTC)
    first = outbound.submit(shop.db, user(shop.admin), "PO-9001", tenant=shop.slug, now=start)
    assert first["status"] == "pending" and first["attempts"] == 1
    assert "a folder drop only carries the ERP's exports out" in str(first["last_error"])
    assert datetime.fromisoformat(str(first["next_attempt_at"])) - start == timedelta(minutes=1)
    # each attempt that fails waits longer, and the fifth gives up and opens one case for the administrator
    waits: list[timedelta] = []
    now = start
    for _ in range(4):
        now = now + timedelta(hours=1)
        outbound.attempt(shop.db, user(shop.admin), int(first["id"]), tenant=shop.slug, now=now)
        row = outbound.listing(shop.db, document_no="PO-9001")[0]
        if row["status"] == "pending" and row["next_attempt_at"] is not None:
            waits.append(datetime.fromisoformat(str(row["next_attempt_at"])) - now)
    assert waits == [timedelta(minutes=2), timedelta(minutes=4), timedelta(minutes=8)]
    final = outbound.listing(shop.db, document_no="PO-9001")[0]
    assert final["status"] == "failed" and final["attempts"] == 5
    assert shop.db.execute(text("select count(*) from task where kind = 'erp_posting'")).scalar() == 1
    # and once it has given up, a further attempt says so instead of trying again
    with pytest.raises(outbound.PostingError, match="gave up"):
        outbound.attempt(shop.db, user(shop.admin), int(first["id"]), tenant=shop.slug, now=now)


def test_a_connector_that_answers_without_its_number_has_not_posted(shop: Shop) -> None:
    api = RestErp(
        {"base_url": "https://erp.example/api", "auth": {"header": "X-Key", "token_setting": "t"},
         "entities": {"po": {"path": "/orders", "post_path": "/orders"}}},
        token="secret",
        name="Client ERP",
    )  # fmt: skip
    api._send_json = lambda url, body: {"ok": True}  # type: ignore[method-assign]  # an answer with no number
    with pytest.raises(ValueError, match="without its own document number"):
        api.post(Document("po", "PO-1", 1, {"document": {}}))
    api._send_json = lambda url, body: {"document_no": "4500000009"}  # type: ignore[method-assign]
    assert api.post(Document("po", "PO-1", 1, {"document": {}})) == "4500000009"
    with pytest.raises(PostingUnsupported, match="only carries the ERP's exports out"):
        from p2p.erp.folder import FolderErp

        FolderErp(Path(".")).post(Document("po", "PO-1", 1, {}))


def test_the_screens_that_keep_the_link_need_the_erp_permission(shop: Shop) -> None:
    admin = shop.headers(shop.admin, "Admin")
    buyer = users.create_user(
        shop.slug,
        f"buyer{uuid.uuid4().hex[:6]}@example.com",
        PASSWORD,
        "Buyer",
        "Buyer",
    )
    assert client.get("/api/erp/freshness", headers=shop.headers(buyer, "Buyer")).status_code == 403
    states = client.get("/api/erp/freshness", headers=admin).json()
    assert [s["entity"] for s in states] == [
        "item_master",
        "bom",
        "stock",
        "open_po",
        "production_plan",
    ]
    assert client.put("/api/erp/freshness/stock", json={"hours": 12}, headers=admin).status_code == 200
    stock = next(s for s in client.get("/api/erp/freshness", headers=admin).json() if s["entity"] == "stock")
    assert stock["threshold_hours"] == 12.0
    matrix = client.get("/api/erp/ownership", headers=admin).json()
    assert {"entity": "item", "field": "standard_price", "owner": "erp"} in matrix
    assert client.post("/api/erp/uom", json={"item_code": "RM-06", "from_uom": "BOX", "to_uom": "NOS", "factor": 0},
                       headers=admin).status_code == 422  # fmt: skip
    assert client.post("/api/erp/postings", json={}, headers=admin).status_code == 422
