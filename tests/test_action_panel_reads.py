"""The action panels use the recorded business facts and the existing action services."""

from decimal import Decimal

from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.orm import Session
from test_invoices import _invoice, ledger  # noqa: F401 - fixtures
from test_orders import _headers, shop  # noqa: F401 - fixtures
from test_receiving import _receive, _sent, store  # noqa: F401 - fixtures
from test_service_entry import TODAY, _service_po, _unordered, svc  # noqa: F401 - fixtures
from test_sourcing import PASSWORD, Outbox, db, outbox  # noqa: F401 - fixtures

from p2p.main import app
from p2p.platform import proposals, users
from p2p.receiving import unordered

client = TestClient(app)


def _ap(db_: Session) -> dict[str, str]:
    slug = db_.info["slug"]
    user = users.create_user(slug, f"panel-ap{db_.info['sfx']}@x.example", PASSWORD, "Panel AP", "AP")
    return _headers(slug, user, "AP")


def test_manual_entry_shows_accepted_receipts_ordered_quantity_and_tax_jurisdiction(
    ledger: Session, outbox: Outbox
) -> None:
    po, _ = _sent(ledger)
    receipt = _receive(ledger, po, "6")
    response = client.get("/api/invoicing/ready", headers=_ap(ledger))

    assert response.status_code == 200, response.text
    line = next(row for row in response.json() if row["po_no"] == po)
    assert (line["ordered"], line["received"], line["available"], line["receipts"]) == ("10", "6", "6", [receipt.no])
    assert line["place_of_supply"] == line["buyer_gstin"][:2]


def test_manual_entry_previews_decimal_totals_without_entering_an_invoice(ledger: Session, outbox: Outbox) -> None:
    po, logins = _sent(ledger)
    _receive(ledger, po, "6")
    headers = _ap(ledger)
    query = {"supplier": "S1", "place": "29", "lines": [f"{po}:1:3:100.42"]}
    denied = client.get(
        "/api/invoicing/preview",
        params=query,
        headers=_headers(ledger.info["slug"], logins["keeper"], "Requester"),
    )

    response = client.get("/api/invoicing/preview", params=query, headers=headers)

    assert denied.status_code == 403
    assert response.status_code == 200, response.text
    result = response.json()
    assert result["lines"] == [{"po_no": po, "line_no": 1, "taxable": "301.26"}]
    assert (result["taxable"], result["cgst"], result["sgst"], result["igst"]) == ("301.26", "0.00", "0.00", "54.23")
    assert Decimal(result["total"]) == Decimal("355")
    assert Decimal(result["round_off"]) == Decimal("-0.49")
    assert result["warnings"] == []
    assert ledger.execute(text("select count(*) from invoice")).scalar_one() == 0


def test_invoice_register_shows_the_order_accepted_receipt_and_document_source(ledger: Session, outbox: Outbox) -> None:
    po, _ = _sent(ledger)
    receipt = _receive(ledger, po, "10")
    invoice = _invoice(ledger, po, channel="portal")

    response = client.get("/api/invoices", headers=_ap(ledger))

    assert response.status_code == 200, response.text
    row = next(row for row in response.json() if row["id"] == invoice.no)
    assert (row["orders"], row["receipts"], row["channel"], row["from_qr"]) == ([po], [receipt.no], "portal", False)
    assert row["received_on"]


def test_invoice_panel_shows_the_recorded_price_variance_and_the_rule_that_blocked_it(
    ledger: Session, outbox: Outbox
) -> None:
    po, _ = _sent(ledger, price="1000")
    receipt = _receive(ledger, po, "10")
    invoice = _invoice(ledger, po, price="1060")

    response = client.get(f"/api/invoices/{invoice.no}", headers=_ap(ledger))

    assert response.status_code == 200, response.text
    record = response.json()
    line = next(row for row in record["match"] if row["line_no"] == 1)
    basis = line["basis"]
    assert record["receipts"] == [receipt.no]
    assert record["to_pay_if_released"] is None  # there is no booked deduction to use yet
    assert (basis["ordered_qty"], basis["received_qty"]) == ("10", "10")
    assert Decimal(basis["compared_rate"]) == Decimal("1000")
    assert Decimal(basis["rate_pct"]) == Decimal("6")
    assert Decimal(basis["compared_taxable"]) == Decimal("10000")
    assert Decimal(line["variance_value"]) == Decimal("600")
    assert Decimal(basis["price_pct_limit"]) == Decimal("2")
    assert Decimal(basis["price_abs_limit"]) == Decimal("500")
    assert Decimal(line["gst"]["charged_total"]) == Decimal("1908")


def test_quality_holds_show_the_stock_unit_and_the_supplier_of_the_held_receipt(store: Session, outbox: Outbox) -> None:
    store.execute(text("update item set inspection_required = true where code = 'A'"))
    store.commit()
    po, logins = _sent(store)
    receipt = _receive(store, po, "10")

    response = client.get("/api/inventory/holds", headers=_headers(store.info["slug"], logins["store"], "Store"))

    assert response.status_code == 200, response.text
    held = next(row for row in response.json()["holds"] if row["gr_no"] == receipt.no)
    assert (held["po_no"], held["item_code"], held["source"]) == (po, "A", "receipt")
    unit = store.execute(text("select base_uom from item where code = 'A'")).scalar_one()
    supplier = store.execute(
        text("select coalesce(trade_name, legal_name) from supplier where code = 'S1'")
    ).scalar_one()
    assert (held["uom"], held["supplier"]) == (unit, supplier)


def test_service_list_distinguishes_an_unbilled_service_from_an_invoice_held_for_confirmation(
    svc: Session, outbox: Outbox
) -> None:
    po, logins = _service_po(svc)
    headers = _headers(svc.info["slug"], logins["keeper"], "Requester")
    path = "/api/services/to-confirm"

    assert client.get(path, headers=headers).json()["lines"][0]["invoice_state"] == "not_invoiced"
    _invoice(svc, po, user=logins["buyer"])

    response = client.get(path, headers=headers)
    assert response.status_code == 200, response.text
    assert response.json()["lines"][0]["invoice_state"] == "held"


def test_unordered_receipt_shows_the_agreed_rate_and_value_after_its_order_is_raised(
    svc: Session, outbox: Outbox
) -> None:
    _, logins = _sent(svc)
    slug = svc.info["slug"]
    no = _unordered(svc, logins["stores"])
    headers = _headers(slug, logins["stores"], "Approver")
    path = "/api/unordered-receipts"
    found = client.get(path, headers=headers).json()[0]
    assert found["id"] == no and found["rate"] is None and found["value"] is None
    assert found["received_by_name"] and found["created_at"]

    proposals.approve(svc, found["proposal_id"], logins["procurement"])
    po = unordered.raise_order(svc, slug, no, logins["buyer"], Decimal("101.25"), as_of=TODAY)

    response = client.get(path, headers=headers)
    assert response.status_code == 200, response.text
    ordered = response.json()[0]
    assert ordered["po_no"] == po and ordered["decided_at"] and ordered["invoice_matched"] is False
    assert (Decimal(ordered["rate"]), Decimal(ordered["value"])) == (Decimal("101.25"), Decimal("303.75"))
