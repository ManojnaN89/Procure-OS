"""Database integration for the SAP connector and the existing audited import path."""

from copy import deepcopy
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any

import httpx
import pytest
from sqlalchemy import text
from test_erp_sync import Shop
from test_erp_sync import shop as shop
from test_sap_connector import DATA, MATERIAL, config, connector

from p2p.agents import autopilot
from p2p.erp import freshness, jobs, sync
from p2p.erp.sap import source_identity
from p2p.platform import worker
from p2p.platform.sod import user

OBSERVED = datetime(2026, 11, 30, 10, tzinfo=UTC)


def _bind(shop: Shop, monkeypatch: pytest.MonkeyPatch, conf: dict[str, Any], answer: Any) -> int:
    erp = connector(conf, answer, tenant=shop.slug)
    binding = f"{shop.slug}/{source_identity(conf)}"
    erp.settings.sap_sandbox_source = binding
    erp.settings.sap_test_source = binding
    monkeypatch.setattr(sync, "_connector", lambda db, connection: erp)
    shop.connection = sync.set_connection(shop.db, user(shop.admin), tenant=shop.slug, kind="api", config=conf)
    return shop.connection


def test_a_broken_sap_snapshot_cannot_advance_stock_freshness_and_retry_replays_once(
    shop: Shop, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Given an initial stock observation and a later product/stock snapshot split across pages
    conf = config("item_master", "stock")
    conf["maps"]["store"]["0010:0001"] = "PLT"
    pages_broken = False
    stock_qty = "4"

    def answer(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/A_Product"):
            return httpx.Response(200, json=DATA["fixtures"]["item_master"]["response"])
        body = deepcopy(DATA["fixtures"]["stock"]["response"])
        body["d"]["results"][0]["MatlWrhsStkQtyInMatlBaseUnit"] = stock_qty
        if pages_broken:
            if "page" in request.url.params:
                return httpx.Response(503)
            body["d"]["__next"] = "?page=2"
        return httpx.Response(200, json=body)

    connection_id = _bind(shop, monkeypatch, conf, answer)
    assert shop.sync(entities=["item_master", "stock"], now=OBSERVED)["status"] == "complete"

    # When a zero balance arrives on a feed with a broken page and a clean retry follows
    pages_broken, stock_qty = True, "0"
    rejected = shop.sync(entities=["stock"], now=OBSERVED + timedelta(minutes=1))
    state = freshness.state(shop.db, "stock", OBSERVED, connection_id=connection_id, required=True)
    assert state.last_synced_at == OBSERVED
    assert rejected["entities"]["stock"]["stale"]
    sql = text("select on_hand from stock_level where item_code = :c and location_code = 'PLT'")
    assert shop.db.execute(sql, {"c": MATERIAL}).scalar_one() == Decimal(4)
    pages_broken = False
    corrected = shop.sync(entities=["stock"], now=OBSERVED + timedelta(minutes=2))
    again = shop.sync(entities=["stock"], now=OBSERVED + timedelta(minutes=3))

    # Then the explicit depletion applies once and no paging cursor advances
    assert shop.db.execute(sql, {"c": MATERIAL}).scalar_one() == Decimal(0)
    assert corrected["entities"]["stock"]["counts"]["updated"] == 1
    assert again["entities"]["stock"]["counts"]["unchanged"] == 1
    assert all(run["entities"]["stock"].get("cursor") is None for run in (rejected, corrected, again))


def test_sap_pr_owns_the_correlated_net_need_only_once_and_keeps_the_planning_evidence(
    shop: Shop, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Given a configured net MRP projection correlated to a planned order and an ERP-owned requisition
    conf = config("item_master", "mrp_results", "planned_orders", "erp_purchase_requests", profile="test")
    conf["maps"]["plant"]["0010"] = "PLT"
    conf["maps"]["department"]["0000000090"] = "DPT"
    samples = {
        fixture["operation"]["collection"]: deepcopy(fixture["response"]) for fixture in DATA["fixtures"].values()
    }
    samples["A_Product"] = deepcopy(DATA["fixtures"]["item_master"]["response"])
    samples["Requirements"]["d"]["results"][0]["to_OwningPR"]["results"][0]["Location"] = "PLT"
    modes = {"mrp": "erp", "request": "erp"}
    monkeypatch.setattr(autopilot, "stage_mode", lambda db, stage, on: modes.get(stage, "off"))
    monkeypatch.setattr(jobs, "enqueue_mrp", lambda *args, **kwargs: pytest.fail("ERP mode queued local MRP"))
    shop.db.execute(
        text("insert into department (code, name) values ('DPT', 'Synthetic department') on conflict do nothing")
    )
    shop.db.commit()

    def answer(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=samples[request.url.path.rsplit("/", 1)[1]])

    _bind(shop, monkeypatch, conf, answer)

    # When the same complete source projection is delivered twice
    entities = list(conf["entities"])
    first = shop.sync(entities=entities, now=OBSERVED)
    replay = shop.sync(entities=entities, now=OBSERVED + timedelta(minutes=1))

    # Then there is one actionable ERP net need and the MRP/plan traces remain evidence
    assert first["status"] == replay["status"] == "complete", first["records"]
    requirements = shop.db.execute(
        text("select source_kind, qty, netted_by_erp from material_requirement where item_code = :c"), {"c": MATERIAL}
    ).all()
    assert requirements == [("erp_pr", Decimal(6), True)]
    evidence = shop.db.execute(
        text("select payload from erp_document_observation where entity = 'mrp_results'")
    ).scalar_one()
    assert evidence["owning_pr"] == "001000" and evidence["planned_order"] == "000066"
    assert replay["counts"]["updated"] == 0


def test_sap_only_enqueues_local_mrp_after_all_required_inputs_succeed(
    shop: Shop, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Given a scoped SAP source sending complete empty input collections
    conf = config(*jobs.MRP_INPUTS, profile="test")
    mode = "local"
    blocked = False
    queue: list[int] = []
    monkeypatch.setattr(autopilot, "stage_mode", lambda db, stage, on: mode if stage == "mrp" else "off")
    monkeypatch.setattr(jobs, "enqueue_mrp", lambda tenant, run_id, connection_id, **kwargs: queue.append(run_id))

    def answer(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            404 if blocked and request.url.path.endswith("A_MatlStkInAcctMod") else 200, json={"d": {"results": []}}
        )

    _bind(shop, monkeypatch, conf, answer)
    # When local, ERP and off modes sync, with one local attempt missing stock
    first = shop.sync(entities=list(conf["entities"]), now=OBSERVED)
    blocked = True
    failed = shop.sync(entities=list(conf["entities"]), now=OBSERVED)
    blocked = False
    for inactive_mode in ("erp", "off"):
        mode = inactive_mode
        shop.sync(entities=list(conf["entities"]), now=OBSERVED)

    # Then only the complete run in local mode queues the existing job
    assert failed["entities"]["stock"]["stale"]
    assert queue == [first["id"]]


def test_sap_local_mrp_nets_four_on_hand_against_ten_once(shop: Shop, monkeypatch: pytest.MonkeyPatch) -> None:
    # Given an SAP order for ten assemblies and four units of its only component
    conf = config(*jobs.MRP_INPUTS, profile="test")
    conf["maps"]["plant"]["0010"] = "PLT"
    conf["maps"]["store"]["0010:0001"] = "PLT"
    conf["entities"]["item_master"]["fields"] = {"make_or_buy": "SyntheticProcurementType"}
    sample = {
        DATA["fixtures"][e]["operation"]["collection"]: deepcopy(DATA["fixtures"][e]["response"])
        for e in conf["entities"]
    }
    parent = sample["A_Product"]["d"]["results"][0]
    parent["SyntheticProcurementType"] = "make"
    component = "000000000000000124"
    sample["A_Product"]["d"]["results"].append({**parent, "Product": component, "SyntheticProcurementType": "buy"})
    sample["MaterialBOMItem"]["d"]["results"][0]["BillOfMaterialItemQuantity"] = "1"
    sample["A_MatlStkInAcctMod"]["d"]["results"][0]["Material"] = component
    sample["A_PurchaseOrder"]["d"]["results"] = []
    monkeypatch.setenv("P2P_PINNED_BUSINESS_DATE", OBSERVED.date().isoformat())
    monkeypatch.setattr(autopilot, "stage_mode", lambda db, stage, on: "local" if stage == "mrp" else "off")
    monkeypatch.setattr(autopilot, "may_do", lambda *args, **kwargs: {"allowed": True})

    def answer(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=sample[request.url.path.rsplit("/", 1)[1]])

    connection_id = _bind(shop, monkeypatch, conf, answer)
    # When the real worker receives the same complete run twice
    synced = shop.sync(entities=list(conf["entities"]), now=OBSERVED)
    assert synced["status"] == "complete", synced["records"]
    job = worker.JobContext(1, shop.slug, {"run_id": synced["id"], "connection_id": connection_id}, OBSERVED)
    jobs._run_mrp(job)
    jobs._run_mrp(job)

    # Then the MRP ledger contains a single six-unit recommendation from the ten/four inputs
    assert shop.db.execute(text("select count(*) from mrp_run")).scalar_one() == 1
    got = shop.db.execute(text("select gross, on_hand, net from mrp_line where item_code = :c"), {"c": component}).one()
    assert got == (Decimal(10), Decimal(4), Decimal(6))


def test_sap_receipt_uses_native_po_line_and_reverses_once_while_finance_stays_observational(
    shop: Shop, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Given a scoped acknowledged order and its receipt, reversal, invoice and part-payment
    conf = config("item_master", "open_po", "goods_receipts", "invoices", "payment_status", profile="test")
    conf["maps"]["store"]["0010:0001"] = "PLT"
    conf["maps"]["supplier"] = {"0000000042": "SUP-001"}
    for entity in ("open_po", "invoices", "payment_status"):
        conf["entities"][entity].setdefault("maps", {})["supplier_code"] = "supplier"
    sample = {
        DATA["fixtures"][e]["operation"]["collection"]: deepcopy(DATA["fixtures"][e]["response"])
        for e in conf["entities"]
    }
    item = sample["A_PurchaseOrder"]["d"]["results"][0]["to_PurchaseOrderItem"]["results"][0]
    item["to_ScheduleLine"]["results"][0]["RoughGoodsReceiptQty"] = "0"
    monkeypatch.setattr(autopilot, "stage_mode", lambda db, stage, on: "erp" if stage in {"po", "receipt"} else "off")

    def answer(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=sample[request.url.path.rsplit("/", 1)[1]])

    _bind(shop, monkeypatch, conf, answer)
    shop.taxed()

    # When the source is synced twice, including the receipt and its reversal in the same snapshot
    assert shop.sync(entities=["open_po"], now=OBSERVED)["status"] == "complete"
    reversal = sample["A_MaterialDocumentHeader"]["d"]["results"][1]["to_MaterialDocumentItem"]["results"][0]
    reversal["QuantityInEntryUnit"] = "2"
    partial = shop.sync(entities=["goods_receipts"], now=OBSERVED)
    assert partial["status"] == "partial"
    assert any("full accepted quantity" in (item["reason"] or "") for item in partial["records"])
    assert shop.db.execute(text("select received_qty from po_line where po_no = '4500000001'")).scalar_one() == 5

    reversal["QuantityInEntryUnit"] = "5"
    corrected = shop.sync(entities=["goods_receipts"], now=OBSERVED)
    assert corrected["status"] == "complete", corrected["records"]
    entities = ["open_po", "goods_receipts", "invoices", "payment_status"]
    first = shop.sync(entities=entities, now=OBSERVED)
    again = shop.sync(entities=entities, now=OBSERVED + timedelta(minutes=1))

    # Then matching uses SAP's native item number and replay makes no new financial or receipt writes
    assert first["status"] == again["status"] == "complete", first["records"]
    assert shop.db.execute(text("select line_no, received_qty from po_line where po_no = '4500000001'")).one() == (
        10,
        Decimal(0),
    )
    assert shop.db.execute(text("select status from goods_receipt")).scalars().all() == ["reversed"]
    assert again["entities"]["goods_receipts"]["counts"]["unchanged"] == 2
    assert shop.db.execute(text("select count(*) from invoice")).scalar_one() == 0
    assert shop.db.execute(text("select count(*) from payment")).scalar_one() == 0
    assert shop.db.execute(
        text(
            "select entity from erp_document_observation where entity in ('invoices', 'payment_status') order by entity"
        )
    ).scalars().all() == ["invoices", "payment_status"]
