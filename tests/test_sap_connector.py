"""Offline SAP scenarios using synthetic, documented OData wire shapes."""

import json
from copy import deepcopy
from pathlib import Path
from typing import Any

import httpx
import pytest

from p2p.config import Settings
from p2p.erp.base import ENTITIES, Document, PostingUnsupported
from p2p.erp.sap import SapErp, source_identity
from p2p.erp.sap_posting import PostingReview

FIXTURE = Path(__file__).parent / "fixtures" / "sap" / "snapshots.json"
DATA = json.loads(FIXTURE.read_text(encoding="utf-8"))
TENANT = "synthetic-sap"
MATERIAL = "000000000000000123"
REFER = "YY1_PlatformPO_PDH"
POSTING = {
    "enabled": True,
    "authorized_nonproduction": True,
    "communication_scenario": "SAP_COM_0053",
    "reference_field": REFER,
    "CompanyCode": "0010",
    "PurchasingOrganization": "0010",
    "PurchasingGroup": "001",
    "PurchaseOrderType": "NB",
    "maps": {
        "plant": {"STORE-CKN": "0010"},
        "store": {"STORE-CKN": "0001"},
        "stock_material": {"M-001": MATERIAL, "M-002": "000000000000000124"},
        "uom": {"EA": "EA"},
        "gst_rate": {"18": "T1"},
        "supplier": {"SUP-01": "0000000042"},
        "payment_terms": {"NET30": "0030"},
        "delivery_terms": {"DAP": "DAP"},
    },
}


def config(*entities: str, profile: str = "sandbox") -> dict[str, Any]:
    return deepcopy(
        {
            "driver": "sap_s4hana",
            "profile": profile,
            "base_url": "https://sandbox.api.sap.com/s4hanacloud"
            if profile == "sandbox"
            else "https://sap-test.example",
            "scope": {
                "edition": "S/4HANA Cloud",
                "system": "SYNTHETIC-S4",
                "client": "100",
                "organisation": {
                    key: POSTING[key] for key in ("CompanyCode", "PurchasingOrganization", "PurchasingGroup")
                }
                | {"Plant": "0010"},
            },
            "entities": {
                e: DATA["fixtures"][e]["operation"] | ({"filter": "Plant eq '0010'"} if profile == "test" else {})
                for e in entities
            },
            "maps": DATA["maps"],
            "currency": DATA["currency"],
            "usable_stock_type": DATA["usable_stock_type"],
            "receipt_movements": DATA["receipt_movements"],
            **({"posting": POSTING} if profile == "test" else {}),
        }
    )


def connector(conf: dict[str, Any], handler: Any, *, tenant: str = TENANT, settings: Settings | None = None) -> SapErp:
    binding = f"{TENANT}/{source_identity(conf)}"
    runtime = settings or Settings(
        _env_file=None,
        sap_sandbox_source=binding,
        sap_sandbox_api_key="synthetic-hub-key",
        sap_test_source=binding,
        sap_test_user="synthetic-user",
        sap_test_password="synthetic-test-password",
        sap_test_posting_source=binding,
        sap_test_bearer_token="",
    )
    return SapErp(conf, settings=runtime, tenant=tenant, transport=httpx.MockTransport(handler))


@pytest.mark.parametrize("entity", ENTITIES)
def test_sap_snapshot_projects_each_canonical_feed(entity: str) -> None:
    # Given the synthetic OData response for a configured SAP operation
    example = DATA["fixtures"][entity]

    def answer(request: httpx.Request) -> httpx.Response:
        assert request.method == "GET"
        assert request.url.path.endswith("/" + example["operation"]["collection"])
        assert request.headers["apikey"] == "synthetic-hub-key"
        return httpx.Response(200, json=example["response"])

    # When every page is read
    result = connector(config(entity), answer).pull(entity)

    # Then projection retains the canonical facts, with no paging link persisted
    assert result.status == "complete", result.note
    assert result.cursor is None
    assert {key: str(result.rows[0][key]) for key in example["expected"]} == example["expected"]
    if entity == "supplier_master":
        assert not any("bank" in key.lower() for key in result.rows[0])
    if entity == "goods_receipts":
        first, second = result.rows
        assert first["erp_receipt_no"].endswith(":2026:5000000001:0001")
        assert second["reverses"] == first["erp_receipt_no"]


@pytest.mark.parametrize("version", [2, 4])
def test_sap_drains_root_and_navigation_pages_and_retries(version: int, monkeypatch: pytest.MonkeyPatch) -> None:
    # Given one product whose language join is split across pages, and a second product added after the boundary
    conf = config("item_master")
    v2 = version == 2
    sample = deepcopy(
        DATA["fixtures"]["item_master"]["response"]["d"]["results"][0] if v2 else DATA["v4"]["response"]["value"][0]
    )
    if not v2:
        conf["entities"]["item_master"] = deepcopy(DATA["v4"]["operation"])
    name = "to_Description" if v2 else "_ProductDescription"
    english = {"Language": "EN", "ProductDescription": "Boundary item"}
    german = {"Language": "DE", "ProductDescription": "Synthetic DE"}
    first = {**sample, name: {"results": [german], "__next": "?nav=2"} if v2 else [german]}
    if not v2:
        first[f"{name}@odata.nextLink"] = "?nav=2"
    second = {**sample, "Product": "000000000000000124"}
    attempts: list[str] = []
    delays: list[float] = []
    monkeypatch.setattr("p2p.erp.sap.sleep", delays.append)

    def wrap(rows: list[dict[str, Any]], link: str | None = None) -> dict[str, Any]:
        page = {"results" if v2 else "value": rows}
        if link:
            page["__next" if v2 else "@odata.nextLink"] = link
        return {"d": page} if v2 else page

    def answer(request: httpx.Request) -> httpx.Response:
        if "nav" in request.url.params:
            return httpx.Response(200, json=wrap([english]))
        if "page" in request.url.params:
            attempts.append("page two")
            if len(attempts) == 1:
                return httpx.Response(429, headers={"Retry-After": "1"})
            return httpx.Response(200, json=wrap([second]))
        return httpx.Response(200, json=wrap([first], "?page=2"))

    # When the continuation and its transient retry succeed
    got = connector(conf, answer).pull("item_master")

    # Then both keys survive, the correct language is used and Retry-After was honored
    assert got.status == "complete", got.note
    assert [row["code"] for row in got.rows] == [MATERIAL, "000000000000000124"]
    assert got.rows[0]["name"] == "Boundary item"
    assert attempts == ["page two", "page two"] and delays == [1]


@pytest.mark.parametrize("problem", ["origin", "service", "loop", "broken", "malformed", "unavailable", "filter"])
def test_sap_discards_the_whole_feed_when_a_page_breaks(problem: str) -> None:
    # Given a complete first page and a bad continuation
    conf = config("item_master")
    conf["entities"]["item_master"]["filter"] = "ProductGroup eq 'RAW'"
    pages = 0
    sample = DATA["fixtures"]["item_master"]["response"]["d"]["results"]
    links = {
        "origin": "https://unrelated.example/service?token=fixture-secret",
        "service": "/s4hanacloud/sap/opu/odata/sap/OTHER/A_Product",
        "loop": "?$filter=ProductGroup%20eq%20%27RAW%27&$expand=to_Description",
        "broken": "?page=2",
        "malformed": "?page=2",
        "unavailable": "?page=2",
        "filter": "?$filter=ProductGroup%20eq%20%27OTHER%27",
    }

    def answer(request: httpx.Request) -> httpx.Response:
        nonlocal pages
        pages += 1
        if pages == 1:
            return httpx.Response(200, json={"d": {"results": sample, "__next": links[problem]}})
        if problem == "malformed":
            return httpx.Response(200, json={"d": {"results": [1]}})
        return httpx.Response(404 if problem == "unavailable" else 503, text="fixture-secret")

    # When SAP stops mid-read
    got = connector(conf, answer).pull("item_master")

    # Then the first page is discarded and the reason carries no remote data or credentials
    assert got.status == "failed" and got.rows == [] and got.cursor is None
    assert "item master" in got.note and "fixture-secret" not in got.note
    assert pages == {"broken": 4, "malformed": 2, "unavailable": 2}.get(problem, 1)


@pytest.mark.parametrize(("status", "wanted"), [(200, "complete"), (401, "failed"), (403, "failed"), (404, "missing")])
def test_sap_distinguishes_empty_authorized_failed_and_missing_reads(status: int, wanted: str) -> None:
    # Given a scoped stock collection that may be empty or inaccessible
    def answer(_: httpx.Request) -> httpx.Response:
        return httpx.Response(status, json={"d": {"results": []}, "untrusted": "opaque-secret"})

    # When the connection is tested and pulled
    erp = connector(config("stock"), answer)

    # Then only the accessible collection passes and error bodies stay private
    got = erp.pull("stock")
    assert got.status == wanted and got.rows == [] and "opaque-secret" not in got.note
    assert erp.test()["ok"] is (status == 200)
    assert erp.pull("item_master").status == "missing"


def test_sap_refuses_unmapped_units_and_ambiguous_canonical_keys() -> None:
    # Given absolute stock rows with either an unknown unit or an ambiguous duplicate key
    sample = DATA["fixtures"]["stock"]["response"]["d"]["results"][0]
    for rows, reason in (([{**sample, "MaterialBaseUnit": "UNKNOWN"}], "uom"), ([sample, sample], "platform key")):
        # When projection reads them
        def answer(_: httpx.Request, samples: list[dict[str, Any]] = rows) -> httpx.Response:
            return httpx.Response(200, json={"d": {"results": samples}})

        got = connector(config("stock"), answer).pull("stock")
        # Then they do not become actionable stock facts
        assert got.status == "failed" and reason in got.note and got.rows == []


def test_sap_keeps_explicit_zero_ignores_blocked_stock_and_does_not_synthesize_absent_keys() -> None:
    # Given a depletion, a blocked lot and no row at all for another location
    sample = DATA["fixtures"]["stock"]["response"]["d"]["results"][0]
    rows = [{**sample, "MatlWrhsStkQtyInMatlBaseUnit": "0"}, {**sample, "InventoryStockType": "02"}]
    # When the scoped snapshot is pulled
    got = connector(config("stock"), lambda _: httpx.Response(200, json={"d": {"results": rows}})).pull("stock")
    # Then the only actionable row is the explicit zero
    assert got.status == "complete"
    assert len(got.rows) == 1 and got.rows[0]["qty"] == 0


def test_sap_credentials_are_bound_to_a_tenant_profile_and_scope() -> None:
    # Given scoped runtime credentials for one tenant
    conf = config("stock")

    def unexpected(_: httpx.Request) -> httpx.Response:
        pytest.fail("A different tenant or source used the credential")

    bound = connector(conf, unexpected)
    # When a different tenant, client or environment attempts the same operation
    altered = deepcopy(conf)
    altered["scope"]["client"] = "101"
    other_tenant = connector(conf, unexpected, tenant="another-tenant", settings=bound.settings)
    other_source = connector(altered, unexpected, settings=bound.settings)
    test_system = connector(config("stock", profile="test"), unexpected, settings=bound.settings)

    # Then all are refused before HTTP
    assert all(erp.pull("stock").status == "failed" for erp in (other_tenant, other_source, test_system))


def approved_order() -> Document:
    return Document(
        "po",
        "PO-SYNTHETIC",
        1,
        {
            "document": {
                "supplier_code": "SUP-01",
                "ship_to_location": "STORE-CKN",
                "payment_terms_code": "NET30",
                "delivery_terms": "DAP",
                "lines": [
                    {
                        "line_no": i,
                        "item_code": f"M-{i:03}",
                        "qty": "5.00",
                        "unit_price": "30.00",
                        "uom": "EA",
                        "gst_rate": "18",
                        "need_by": "2026-11-30",
                    }
                    for i in (1, 2)
                ],
            }
        },
    )


def test_sap_hub_refuses_to_post_before_using_http() -> None:
    # Given an approved order and the sandbox
    def unexpected(_: httpx.Request) -> httpx.Response:
        pytest.fail("Sandbox posting issued an SAP request")

    erp = connector(config("open_po"), unexpected)
    # When posting is attempted, then the sandbox refusal is explicit
    with pytest.raises(PostingUnsupported, match="read-only"):
        erp.post(approved_order())


@pytest.mark.parametrize("outcome", ["accepted", "timeout_after_accept", "unknown", "conflict"])
def test_sap_uses_a_csrf_session_and_verifies_the_approved_order_before_returning_its_number(outcome: str) -> None:
    # Given an authorized source and a native SAP order that may or may not have been created
    remote: dict[str, Any] = {}
    creates: list[dict[str, Any]] = []
    intents: list[str] = []

    def answer(request: httpx.Request) -> httpx.Response:
        assert request.url.params["sap-client"] == "100"
        assert request.headers["Authorization"].startswith("Basic ")
        if request.headers.get("X-CSRF-Token") == "Fetch":
            return httpx.Response(
                200, headers={"X-CSRF-Token": "synthetic-csrf", "Set-Cookie": "sid=fixture; Path=/; Secure"}
            )
        if request.method == "POST":
            assert intents == ["journaled"]
            assert request.headers["X-CSRF-Token"] == "synthetic-csrf" and request.headers["Cookie"] == "sid=fixture"
            body = json.loads(request.content)
            creates.append(body)
            assert len(body["to_PurchaseOrderItem"]) == 2
            assert all(item["NetPriceAmount"] == "30.00" for item in body["to_PurchaseOrderItem"])
            if outcome != "unknown":
                remote.update({**body, "PurchaseOrder": "4500000030"})
                remote["to_PurchaseOrderItem"] = {
                    "results": [
                        {
                            **item,
                            "PurchaseOrderItem": f"{index * 10:05}",
                            "to_ScheduleLine": {"results": item["to_ScheduleLine"]},
                        }
                        for index, item in enumerate(body["to_PurchaseOrderItem"], 1)
                    ]
                }
                if outcome == "conflict":
                    remote["to_PurchaseOrderItem"]["results"][1]["OrderQuantity"] = "99"
            if outcome in {"unknown", "timeout_after_accept"}:
                raise httpx.ReadTimeout("sensitive remote value", request=request)
            return httpx.Response(201, json={"d": {"PurchaseOrder": "unverified-create-response"}})
        assert REFER in request.url.params["$filter"]
        return httpx.Response(200, json={"d": {"results": [remote] if remote else []}})

    erp = connector(config("open_po", profile="test"), answer)

    # When the first response is reconciled by the platform reference
    def post() -> str:
        return erp.post_order(approved_order(), before_create=lambda: intents.append("journaled"))

    if outcome in {"unknown", "conflict"}:
        with pytest.raises(PostingReview, match="Verify|different items"):
            post()
        with pytest.raises(PostingReview):
            erp.post_order(approved_order(), reconcile_only=True)
    else:
        assert post() == "4500000030"
        assert post() == "4500000030"
        assert erp.verify_posting(approved_order(), reconcile_only=True).lines == {"10": "00001", "20": "00002"}

    # Then a retry or conflict never produces another create
    assert len(creates) == 1


def test_sap_sums_distinct_unrestricted_batches_in_one_location() -> None:
    # Given two ordinary stock batches at the same source location
    sample = DATA["fixtures"]["stock"]["response"]["d"]["results"][0]
    rows = [
        {**sample, "Batch": "0001", "MatlWrhsStkQtyInMatlBaseUnit": "0.01"},
        {**sample, "Batch": "0002", "MatlWrhsStkQtyInMatlBaseUnit": "0.02"},
    ]
    # When the stock snapshot is read
    got = connector(config("stock"), lambda _: httpx.Response(200, json={"d": {"results": rows}})).pull("stock")
    # Then only the absolute decimal total reaches the writer
    assert got.status == "complete" and len(got.rows) == 1
    assert str(got.rows[0]["qty"]) == "0.03"


def test_sap_requires_a_representable_material_conversion() -> None:
    # Given one SAP conversion with a repeating decimal factor
    body = deepcopy(DATA["fixtures"]["unit_conversions"]["response"])
    unit = body["d"]["results"][0]["to_ProductUnitsOfMeasure"]["results"][0]
    unit["QuantityNumerator"], unit["QuantityDenominator"] = "1", "3"
    # When the conversion is read, then no rounded factor can enter the ERP import
    got = connector(config("unit_conversions"), lambda _: httpx.Response(200, json=body)).pull("unit_conversions")
    assert got.status == "failed" and "exact decimal" in got.note


def test_sap_keeps_the_cancelled_sales_order_and_closing_purchase_order_explicit() -> None:
    # Given SAP's explicit sales rejection and final-delivery flags
    sales = deepcopy(DATA["fixtures"]["sales_orders"]["response"])
    sales["d"]["results"][0]["to_Item"]["results"][0]["SalesDocumentRjcnReason"] = "01"
    purchase = deepcopy(DATA["fixtures"]["open_po"]["response"])
    items = purchase["d"]["results"][0]["to_PurchaseOrderItem"]["results"]
    items[0]["IsCompletelyDelivered"] = True
    items.append({**deepcopy(items[0]), "PurchaseOrderItem": "00020"})
    # When each feed is read
    sales_result = connector(config("sales_orders"), lambda _: httpx.Response(200, json=sales)).pull("sales_orders")
    po_result = connector(config("open_po"), lambda _: httpx.Response(200, json=purchase)).pull("open_po")
    # Then terminal facts retain their native identities and the relevant original quantity
    assert sales_result.rows[0]["status"] == "cancelled" and sales_result.rows[0]["qty"] == 6
    assert po_result.rows[0]["status"] == "closed" and po_result.rows[0]["qty"] == 0
    assert po_result.rows[0]["ordered_qty"] == 10 and po_result.rows[0]["po_line_no"] == "00010"
    assert [row["po_line_no"] for row in po_result.rows] == ["00010", "00020"]


@pytest.mark.parametrize("changed", [False, True])
def test_sap_checks_snapshot_source_time_across_all_pages(changed: bool) -> None:
    # Given a verified source timestamp header and a two-page empty snapshot
    conf = config("stock")
    conf["entities"]["stock"]["source_timestamp_header"] = "Last-Modified"

    def answer(request: httpx.Request) -> httpx.Response:
        later = "page" in request.url.params
        date = "Mon, 30 Nov 2026 10:00:01 GMT" if later and changed else "Mon, 30 Nov 2026 10:00:00 GMT"
        rows = {"results": []} if later else {"results": [], "__next": "?page=2"}
        return httpx.Response(200, json={"d": rows}, headers={"Last-Modified": date})

    # When the snapshot is read
    result = connector(conf, answer).pull("stock")

    # Then an unchanged timestamp is retained and an inconsistent snapshot fails
    assert result.status == ("failed" if changed else "complete")
    assert (result.exported_at.isoformat() if result.exported_at else None) == (
        None if changed else "2026-11-30T10:00:00+00:00"
    )
