"""The SAP OData V2 purchase order test-system handoff."""

import hashlib
import re
from collections.abc import Callable
from dataclasses import dataclass
from decimal import Decimal, DecimalException
from typing import Any

import httpx

from p2p.erp.base import Document
from p2p.erp.sap import SapErp, SapError, SapSession
from p2p.erp.sap_mapping import day, identifier, mapped, number
from p2p.formulas.money import round_money

SERVICE = "sap/opu/odata/sap/API_PURCHASEORDER_PROCESS_SRV"
COLLECTION = "A_PurchaseOrder"
ITEMS = "to_PurchaseOrderItem"
SCHEDULE = "to_ScheduleLine"
EXPAND = f"{ITEMS},{ITEMS}/{SCHEDULE}"


class PostingReview(SapError):
    """The platform must stop automatic create attempts and open a review case."""


@dataclass(frozen=True)
class VerifiedOrder:
    number: str
    lines: dict[str, str]  # Native SAP item number to approved platform item number.


def _literal(value: str) -> str:
    return "'" + value.replace("'", "''") + "'"


def _reference(erp: SapErp, document: Document) -> str:
    value = f"{erp.tenant}/{erp.source}/{document.entity}/{document.number}/{document.version}"
    return hashlib.sha256(value.encode()).hexdigest()


def _lines(erp: SapErp, frozen: dict[str, Any], plant: str, store: str) -> list[dict[str, Any]]:
    maps = erp.config["posting"]["maps"]
    lines = []
    for item in frozen["lines"]:
        if item.get("status") == "cancelled" or item.get("price_record_id") is not None:
            raise SapError("Review cancelled or contract purchase order items before posting to SAP.")
        if item.get("line_no") is None or not re.fullmatch(r"[1-9][0-9]{0,4}", str(item["line_no"])):
            raise SapError("Provide a valid platform order line number for SAP.")
        qty = number(item.get("qty"), "approved quantity")
        price = number(item.get("unit_price"), "approved unit price")
        rate = number(item.get("gst_rate"), "approved GST rate")
        if qty <= 0 or price < 0 or price != round_money(price) or rate < 0:
            raise SapError("Check the approved SAP quantity, price and rate.")
        unit = mapped(item.get("uom"), maps, "uom")
        material = mapped(item.get("item_code"), maps, "stock_material")
        delivery = day(item.get("need_by"), "approved delivery date")
        lines.append(
            {
                "PurchaseOrderItem": str(item["line_no"]).zfill(5),
                "Material": material,
                "Plant": plant,
                "StorageLocation": store,
                "OrderQuantity": format(qty, "f"),
                "PurchaseOrderQuantityUnit": unit,
                "OrderPriceUnit": unit,
                "NetPriceAmount": format(price, "f"),
                "NetPriceQuantity": "1",
                "TaxCode": mapped(format(rate.normalize(), "f"), maps, "gst_rate"),
                SCHEDULE: [
                    {"ScheduleLineDeliveryDate": f"{delivery}T00:00:00", "ScheduleLineOrderQuantity": format(qty, "f")}
                ],
            }
        )
    if not lines or len({line["PurchaseOrderItem"] for line in lines}) != len(lines):
        raise SapError("Provide distinct approved items for the SAP purchase order.")
    return lines


def _body(erp: SapErp, document: Document, reference: str, reference_field: str) -> dict[str, Any]:
    cfg = erp.config["posting"]
    if cfg.get("authorized_nonproduction") is not True or not identifier(
        cfg.get("communication_scenario"), "authorized purchase order communication scenario"
    ):
        raise SapError("Confirm this non-production SAP system and its purchase order communication scenario.")
    binding = f"{erp.tenant}/{erp.source}"
    if erp.settings.sap_test_posting_source != binding:
        raise SapError("Enable SAP posting for this authorized tenant and source in the runtime settings.")
    frozen = document.payload["document"]
    maps = cfg["maps"]
    header = {}
    org = erp.config["scope"]["organisation"]
    for key in ("CompanyCode", "PurchasingOrganization", "PurchasingGroup"):
        value = identifier(cfg.get(key), key)
        if value != org.get(key):
            raise SapError("Keep the SAP purchase order organization within the authorized source scope.")
        header[key] = value
    location = frozen.get("ship_to_location")
    plant = mapped(location, maps, "plant")
    store = mapped(location, maps, "store")
    if plant != org.get("Plant"):
        raise SapError("Use an approved delivery location in the authorized SAP test plant.")
    currency = identifier(erp.config.get("currency"), "company currency")
    if not re.fullmatch(r"[A-Z]{3}", currency):
        raise SapError("Configure the SAP test company's currency.")
    if frozen.get("charges") or frozen.get("contract_code"):
        raise SapError("Map approved charges and contract conditions before posting this purchase order to SAP.")
    return {
        **header,
        "PurchaseOrderType": identifier(cfg.get("PurchaseOrderType"), "purchase order type"),
        "Supplier": mapped(frozen.get("supplier_code"), maps, "supplier"),
        "DocumentCurrency": currency,
        "PaymentTerms": mapped(frozen.get("payment_terms_code"), maps, "payment_terms"),
        "IncotermsClassification": mapped(frozen.get("delivery_terms"), maps, "delivery_terms"),
        reference_field: reference,
        ITEMS: _lines(erp, frozen, plant, store),
    }


def _same_item(expected: dict[str, Any], actual: dict[str, Any]) -> bool:
    for key in ("Material", "Plant", "StorageLocation", "PurchaseOrderQuantityUnit", "OrderPriceUnit", "TaxCode"):
        if actual.get(key) != expected[key]:
            return False
    for key in ("OrderQuantity", "NetPriceAmount", "NetPriceQuantity"):
        if number(actual.get(key), key) != Decimal(expected[key]):
            return False
    got = actual["schedule"]
    schedule = expected[SCHEDULE][0]
    return day(got.get("ScheduleLineDeliveryDate"), "SAP delivery date") == schedule["ScheduleLineDeliveryDate"][
        :10
    ] and number(got.get("ScheduleLineOrderQuantity"), "SAP scheduled quantity") == Decimal(
        schedule["ScheduleLineOrderQuantity"]
    )


def _lookup(session: SapSession, reference_field: str, expected: dict[str, Any]) -> VerifiedOrder | None:
    url = session.endpoint(
        COLLECTION,
        {
            "$filter": (
                f"{reference_field} eq {_literal(expected[reference_field])}"
                f" and CompanyCode eq {_literal(expected['CompanyCode'])}"
            ),
            "$expand": EXPAND,
        },
    )
    hits = list(session.pages(url))
    if not hits:
        return None
    if len(hits) != 1:
        raise PostingReview(
            "Several SAP orders have this platform reference. Reconcile them with the SAP administrator."
        )
    raw, page = hits[0]
    if any(raw.get(key) != value for key, value in expected.items() if key != ITEMS):
        raise PostingReview(
            "The SAP order with this platform reference has a different header. Review it before posting."
        )
    navigation = {"item": {"name": ITEMS, "mode": "many", "nav": {"schedule": {"name": SCHEDULE}}}}
    items = [result["item"] for result in session.enrich(raw, page, navigation)]
    by_no = {}
    for item in items:
        native = identifier(item.get("PurchaseOrderItem"), "SAP purchase order item number")
        if not re.fullmatch(r"[0-9]{1,5}", native) or int(native) <= 0:
            raise PostingReview("SAP returned an invalid native purchase order item number.")
        by_no[str(int(native))] = item
    wanted = expected[ITEMS]
    if len(items) != len(by_no) or len(by_no) != len(wanted):
        raise PostingReview("The SAP order with this platform reference has different items. Review it before posting.")
    links: dict[str, str] = {}
    for item in wanted:
        matches = [key for key, actual in by_no.items() if _same_item(item, actual)]
        if len(matches) != 1 or matches[0] in links:
            raise PostingReview(
                "The SAP order with this platform reference has different items or ambiguous matches. Review the order."
            )
        links[matches[0]] = item["PurchaseOrderItem"]
    native_order = identifier(raw.get("PurchaseOrder"), "native SAP purchase order number")
    if not re.fullmatch(r"[0-9]{10}", native_order):
        raise PostingReview("SAP did not return a valid native purchase order number.")
    return VerifiedOrder(native_order, links)


def _reconcile(session: SapSession, reference_field: str, expected: dict[str, Any]) -> VerifiedOrder:
    try:
        number_found = _lookup(session, reference_field, expected)
    except PostingReview:
        raise
    except (ValueError, KeyError, TypeError, DecimalException):
        raise PostingReview("SAP order creation could not be verified. Check the platform reference in SAP.") from None
    if number_found is None:
        raise PostingReview(
            "SAP may have accepted the create. Verify the platform reference before any further posting."
        )
    return number_found


def post_order(
    erp: SapErp,
    document: Document,
    *,
    reconcile_only: bool,
    before_create: Callable[[], None] | None,
) -> VerifiedOrder:
    try:
        cfg = erp.config["posting"]
        reference_field = identifier(cfg.get("reference_field"), "searchable idempotency field")
        if not re.fullmatch(r"YY1_[A-Za-z0-9_]+", reference_field):
            raise SapError("Configure a dedicated writable and searchable SAP purchase order reference field.")
        expected = _body(erp, document, _reference(erp, document), reference_field)
        items = expected[ITEMS]
        signatures = {
            (
                item["Material"],
                Decimal(item["OrderQuantity"]),
                item["PurchaseOrderQuantityUnit"],
                Decimal(item["NetPriceAmount"]),
                item["TaxCode"],
                item[SCHEDULE][0]["ScheduleLineDeliveryDate"],
            )
            for item in items
        }
        if len(signatures) != len(items):
            raise SapError(
                "Resolve identical approved SAP order items before posting so later receipts can match them."
            )
    except (KeyError, TypeError, AttributeError, DecimalException):
        raise SapError("Complete the SAP posting profile and approved order data before sending.") from None
    service = cfg.get("service", SERVICE)
    with SapSession(erp, service, 2) as session:
        if reconcile_only:
            return _reconcile(session, reference_field, expected)
        existing = _lookup(session, reference_field, expected)
        if existing is not None:
            return existing
        token_reply = session.read(session.endpoint(COLLECTION, {"$top": "0"}), headers={"X-CSRF-Token": "Fetch"})
        token = token_reply.headers.get("X-CSRF-Token")
        if not token or token.lower() in {"required", "fetch"}:
            raise SapError("Ask the SAP administrator to enable the purchase order CSRF session.")
        if before_create is not None:
            before_create()
        try:
            session.client.post(session.endpoint(COLLECTION), json=expected, headers={"X-CSRF-Token": token})
        except (httpx.HTTPError, ValueError):
            # A transport failure can happen after SAP commits. Lookup is the only next operation.
            pass
        return _reconcile(session, reference_field, expected)
