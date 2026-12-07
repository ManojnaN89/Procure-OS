"""Synthetic OData v4 service for the Dynamics connector and its audited sync path."""

import json
import re
from collections.abc import Iterable
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any
from urllib.parse import parse_qs

import httpx
import pytest
from sqlalchemy import text
from test_erp_connectors import Shop
from test_erp_connectors import shop as shop

from p2p.erp import dynamics365, external_ref, sync
from p2p.erp.base import Document, PostingUnsupported
from p2p.platform.sod import user

STAMP = "2026-11-30T09:00:00Z"
NEW_STAMP = "2026-12-01T09:00:00Z"
NOW = datetime(2026, 12, 2, 9, tzinfo=UTC)
MOCK_CREDENTIAL = "synthetic input for MockTransport"
ORIGIN = "https://dynamics.example"
PROFILE = {
    "driver": "dynamics365",
    "resource_url": ORIGIN,
    "tenant_id": "00000000-0000-0000-0000-000000000001",
    "client_id": "00000000-0000-0000-0000-000000000002",
    "company": "IN01",
    "post_action": "ProcureOSPostPurchaseOrder",
}


class DynamicsService:
    def __init__(self) -> None:
        self.rows: dict[str, list[dict[str, Any]]] = {
            "ReleasedProductsV2": [
                {
                    "ItemNumber": "DYN-01",
                    "ProductName": "Casting",
                    "ProductGroupId": "RAW",
                    "InventoryUnitSymbol": "NOS",
                },
                {
                    "ItemNumber": "DYN-02",
                    "ProductName": "Washer",
                    "ProductGroupId": "RAW",
                    "InventoryUnitSymbol": "NOS",
                },
            ],
            "VendorsV2": [{"VendorAccountNumber": "SUP-001", "VendorOrganizationName": "Sahyadri Castings"}],
            "PurchaseRequisitionLines": [
                {
                    "PurchaseRequisitionNumber": "REQ-1",
                    "LineNumber": 10,
                    "ItemNumber": "DYN-01",
                    "RequestedPurchaseQuantity": "4.2500",
                    "PurchaseUnitSymbol": "NOS",
                    "RequestedDate": "2026-12-03",
                    "ReceivingSiteId": "PLT-CKN",
                    "RequisitionStatus": "Approved",
                },
            ],  # fmt: skip
            "PurchaseOrderHeadersV2": [
                {
                    "PurchaseOrderNumber": "DYN-PO-1",
                    "OrderVendorAccountNumber": "SUP-001",
                    "DocumentApprovalStatus": "Confirmed",
                    "PurchaseOrderStatus": "Backorder",
                },
            ],  # fmt: skip
            "PurchaseOrderLines": [
                {
                    "PurchaseOrderNumber": "DYN-PO-1",
                    "LineNumber": 10,
                    "ItemNumber": "DYN-01",
                    "OrderedPurchaseQuantity": "5",
                    "PurchaseUnitSymbol": "NOS",
                    "PurchasePrice": "125.05",
                    "ConfirmedDeliveryDate": "2026-12-02T00:00:00Z",
                    "ReceivingSiteId": "PLT-CKN",
                },
                {
                    "PurchaseOrderNumber": "DYN-PO-1",
                    "LineNumber": 20,
                    "ItemNumber": "DYN-02",
                    "OrderedPurchaseQuantity": "7",
                    "PurchaseUnitSymbol": "NOS",
                    "PurchasePrice": "2.50",
                    "ConfirmedDeliveryDate": "2026-12-02T00:00:00Z",
                    "ReceivingSiteId": "PLT-CKN",
                },
            ],  # fmt: skip
            "ProductReceiptLines": [
                {
                    "ProductReceiptNumber": "GR-1",
                    "ProductReceiptLineNumber": 1,
                    "PurchaseOrderNumber": "DYN-PO-1",
                    "PurchaseOrderLineNumber": 10,
                    "ProductReceiptDate": "2026-12-01",
                    "ReceivedPurchaseQuantity": "2",
                    "ItemNumber": "DYN-01",
                    "PurchaseUnitSymbol": "NOS",
                },
            ],  # fmt: skip
            "VendorInvoiceHeaders": [
                {
                    "InvoiceNumber": "INV-1",
                    "InvoiceVendorAccountNumber": "SUP-001",
                    "PurchaseOrderNumber": "DYN-PO-1",
                    "InvoiceDate": "2026-12-01",
                    "InvoiceNetAmount": "250.10",
                    "InvoiceSalesTaxAmount": "45.02",
                    "InvoiceAmount": "295.12",
                    "CurrencyCode": "INR",
                    "InvoiceStatus": "Posted",
                },
            ],  # fmt: skip
        }
        self.requests: list[httpx.Request] = []
        self.issued = 0
        self.replies: list[int] = []
        self.postings: dict[str, dict[str, Any]] = {}
        self.bad_ack = False
        self.foreign_page = False

    @staticmethod
    def _selected(rows: Iterable[dict[str, Any]], condition: str) -> list[dict[str, Any]]:
        modified = re.search(r"modifiedon ge (\S+)", condition)
        order = re.search(r"PurchaseOrderNumber eq '([^']+)'", condition)
        return [
            row
            for row in rows
            if (not modified or row.get("modifiedon", STAMP) >= modified[1])
            and (not order or row.get("PurchaseOrderNumber") == order[1])
        ]

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        if request.url.host == "login.microsoftonline.com":
            assert request.url.path == f"/{PROFILE['tenant_id']}/oauth2/v2.0/token"
            assert "Authorization" not in request.headers
            assert parse_qs(request.content.decode()) == {
                "grant_type": ["client_credentials"],
                "client_id": [PROFILE["client_id"]],
                "client_secret": [MOCK_CREDENTIAL],
                "scope": [ORIGIN + "/.default"],
            }
            self.issued += 1
            return httpx.Response(200, json={"access_token": f"synthetic-bearer-{self.issued}"})
        assert request.url.host == "dynamics.example"
        assert request.headers["Authorization"] == f"Bearer synthetic-bearer-{self.issued}"
        if self.replies:
            return httpx.Response(self.replies.pop(0), headers={"Retry-After": "2"})
        feed = request.url.path.rsplit("/", 1)[1]
        if request.method == "POST":
            assert feed == PROFILE["post_action"]
            body = json.loads(request.content)
            assert body["Company"] == PROFILE["company"]
            key = body["IdempotencyKey"]
            prior = self.postings.setdefault(key, body)
            assert prior == body
            return httpx.Response(
                200, json={"PurchaseOrderNumber": "" if self.bad_ack else "ERP-0024", "IdempotencyKey": key}
            )
        rows = self._selected(self.rows[feed], request.url.params["$filter"])
        offset = int(request.url.params.get("$skiptoken", "0"))
        result: dict[str, Any] = {
            "value": [{"dataAreaId": "IN01", "modifiedon": STAMP, **row} for row in rows[offset : offset + 1]]
        }
        if offset + 1 < len(rows) and "$top" not in request.url.params:
            next_page = request.url.copy_merge_params({"$skiptoken": str(offset + 1)})
            result["@odata.nextLink"] = (
                "https://unrelated.example/data/ReleasedProductsV2" if self.foreign_page else str(next_page)
            )
        return httpx.Response(200, json=result)

    def connector(self, tenant: str = "synthetic-shop", **overrides: Any) -> dynamics365.DynamicsErp:
        return dynamics365.DynamicsErp(
            {**PROFILE, **overrides}, secret=MOCK_CREDENTIAL, tenant=tenant, transport=httpx.MockTransport(self)
        )


@pytest.fixture
def service() -> DynamicsService:
    return DynamicsService()


def test_maps_all_dynamics_feeds_and_follows_odata_pages(service: DynamicsService) -> None:
    connector = service.connector()
    assert connector.test()["ok"]
    assert connector.pull("item_master").rows == [
        {"code": "DYN-01", "name": "Casting", "category_code": "RAW", "base_uom": "NOS"},
        {"code": "DYN-02", "name": "Washer", "category_code": "RAW", "base_uom": "NOS"},
    ]
    assert connector.pull("supplier_master").rows == [{"code": "SUP-001", "legal_name": "Sahyadri Castings"}]
    assert connector.pull("erp_purchase_requests").rows[0]["status"] == "open"
    orders = connector.pull("open_po").rows
    assert [line["source_line"] for line in orders] == [10, 20]
    assert orders[0] == {
        "po_no": "DYN-PO-1", "supplier_code": "SUP-001", "status": "acknowledged", "source_line": 10,
        "item_code": "DYN-01", "uom": "NOS", "qty": "5", "price": "125.05", "promised_date": "2026-12-02",
        "location_code": "PLT-CKN",
    }  # fmt: skip
    receipt = connector.pull("goods_receipts").rows[0]
    assert receipt["po_line_no"] == 10 and receipt["qty_received"] == "2" and "GR-1" in receipt["erp_receipt_no"]
    assert connector.pull("invoices").rows[0]["total"] == "295.12"
    assert any(request.url.params.get("$skiptoken") == "1" for request in service.requests)
    assert connector.pull("stock").status == "missing"


def test_delta_replays_equal_timestamps_and_hydrates_a_whole_changed_order(service: DynamicsService) -> None:
    connector = service.connector()
    items = connector.pull("item_master")
    orders = connector.pull("open_po")
    # A line changes earlier than the newest header time. Its independent checkpoint keeps that change visible.
    service.rows["PurchaseOrderHeadersV2"][0]["modifiedon"] = NEW_STAMP
    headers_ahead = connector.pull_since("open_po", orders.cursor)
    service.rows["PurchaseOrderLines"][1].update(OrderedPurchaseQuantity="12", modifiedon="2026-11-30T12:00:00Z")
    service.rows["ReleasedProductsV2"][0]["modifiedon"] = NEW_STAMP
    changed = connector.pull_since("open_po", headers_ahead.cursor)
    refreshed = connector.pull_since("item_master", items.cursor)
    assert [(row["source_line"], row["qty"]) for row in changed.rows] == [(10, "5"), (20, "12")]
    assert [row["code"] for row in refreshed.rows] == ["DYN-01", "DYN-02"]
    assert [row["code"] for row in connector.pull_since("item_master", refreshed.cursor).rows] == ["DYN-01"]
    assert any(f"modifiedon ge {STAMP}" in request.url.params.get("$filter", "") for request in service.requests)


def test_dataverse_reads_the_configured_collection_and_property_names(service: DynamicsService) -> None:
    service.rows["msdyn_sharedproductdetails"] = [
        {"msdyn_itemnumber": "DYN-03", "msdyn_name": "Actuator", "p2p_category": "RAW"},
    ]
    connector = service.connector(
        api="dataverse",
        enabled_entities=["item_master"],
        entities={
            "item_master": {
                "collection": "msdyn_sharedproductdetails",
                "fields": {"code": "msdyn_itemnumber", "name": "msdyn_name", "category_code": "p2p_category"},
            }
        },
    )
    assert connector.pull("item_master").rows == [{"code": "DYN-03", "name": "Actuator", "category_code": "RAW"}]
    assert service.requests[-1].url.path == "/api/data/v9.2/msdyn_sharedproductdetails"
    assert "cross-company" not in service.requests[-1].url.params


def test_rate_limit_and_expired_token_retry_the_same_page(
    service: DynamicsService, monkeypatch: pytest.MonkeyPatch
) -> None:
    waited: list[float] = []
    monkeypatch.setattr(dynamics365, "sleep", waited.append)
    service.replies = [429, 401]
    result = service.connector().pull("item_master")
    assert result.status == "complete" and len(result.rows) == 2
    assert service.issued == 2 and waited == [2]
    calls = [request for request in service.requests if request.method == "GET"]
    assert calls[0].url == calls[1].url == calls[2].url


def test_foreign_page_and_persistent_auth_failure_return_no_rows_or_cursor(service: DynamicsService) -> None:
    service.foreign_page = True
    connector = service.connector()
    bad_page = connector.pull("item_master")
    assert bad_page.status == "failed" and not bad_page.rows and bad_page.cursor is None
    assert "outside" in bad_page.note
    service.replies = [401, 401]
    denied = connector.pull("item_master")
    assert denied.status == "failed" and "refused access" in denied.note and service.issued == 2


def test_posts_one_complete_po_and_requires_a_native_acknowledgement(service: DynamicsService) -> None:
    connector = service.connector()
    order = Document("po", "PO-APP-01", 1, {"document": {"lines": [{"line_no": 10, "unit_price": "125.05"}]}})
    service.bad_ack = True
    with pytest.raises(ValueError, match="its own order number"):
        connector.post(order)
    service.bad_ack = False
    assert connector.post(order) == "ERP-0024"
    assert len(service.postings) == 1
    body = next(iter(service.postings.values()))
    assert body["PlatformOrderNumber"] == order.number and body["PlatformVersion"] == order.version
    assert json.loads(body["OrderSnapshot"]) == order.payload["document"]
    service.connector(tenant="another-synthetic-shop").post(order)
    assert len(service.postings) == 2
    with pytest.raises(PostingUnsupported):
        service.connector(post_action=None).post(order)


def test_a_bad_row_is_logged_and_resync_uses_the_same_items(
    shop: Shop, service: DynamicsService, monkeypatch: pytest.MonkeyPatch
) -> None:
    actor = user(shop.admin)
    monkeypatch.setattr(
        dynamics365.DynamicsErp, "_client", lambda self: httpx.Client(transport=httpx.MockTransport(service))
    )
    shop.connection = sync.set_connection(
        shop.db, actor, tenant=shop.slug, kind="api", config=PROFILE, client_secret=MOCK_CREDENTIAL
    )
    connected = sync.test_connection(shop.db, shop.connection)
    assert connected["ok"] and connected["system"] == "Microsoft Dynamics 365"
    stored = shop.db.execute(
        text("select config from erp_connection where id = :id"), {"id": shop.connection}
    ).scalar_one()
    sealed = stored[dynamics365.CREDENTIAL_FIELD]
    assert MOCK_CREDENTIAL not in json.dumps(stored) and dynamics365.load_secret(stored) == MOCK_CREDENTIAL
    audit = json.dumps(shop.db.execute(text("select to_jsonb(a) from audit_event a")).scalars().all())
    assert MOCK_CREDENTIAL not in audit and sealed not in audit

    service.rows["ReleasedProductsV2"][1]["ProductGroupId"] = "UNKNOWN"
    first = shop.sync(entities=["item_master"], now=NOW)
    assert first["status"] == "partial" and not first["entities"]["item_master"]["cursor_accepted"]
    assert next(r for r in first["records"] if r["outcome"] == "rejected")["reason"] == (
        "category UNKNOWN is not an item category"
    )
    assert shop.db.execute(text("select code from item")).scalars().all() == ["DYN-01"]

    service.rows["ReleasedProductsV2"][1]["ProductGroupId"] = "RAW"
    corrected = shop.sync(entities=["item_master"], now=NOW + timedelta(minutes=1))
    repeated = shop.sync(entities=["item_master"], now=NOW + timedelta(minutes=2))
    assert corrected["entities"]["item_master"]["counts"]["loaded"] == 1
    assert repeated["entities"]["item_master"]["counts"]["unchanged"] == 2
    assert shop.db.execute(text("select count(*) from item")).scalar_one() == 2
    assert external_ref.resolve(shop.db, "item", dynamics365.source_identity(stored), "DYN-01") == "DYN-01"

    shop.rates()
    orders = shop.sync(entities=["open_po", "goods_receipts", "invoices"], now=NOW)
    assert orders["status"] == "complete", orders["records"]
    assert shop.db.execute(text("select line_no, received_qty from po_line order by line_no")).all() == [
        (10, Decimal(2)),
        (20, Decimal(0)),
    ]
    replay = shop.sync(entities=["open_po", "goods_receipts", "invoices"], now=NOW + timedelta(minutes=1))
    assert replay["entities"]["goods_receipts"]["counts"]["unchanged"] == 1
    assert shop.db.execute(text("select count(*) from goods_receipt")).scalar_one() == 1
