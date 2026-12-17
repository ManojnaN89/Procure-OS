"""Regression coverage for document entry limits and plain validation messages."""

from datetime import date
from decimal import Decimal
from unittest.mock import Mock

import pytest
from fastapi import HTTPException

from p2p.formulas import matching, quantities
from p2p.formulas.replenishment import purchase_quantity
from p2p.platform import input_policy, payment_api, ui_api
from p2p.platform.routing import TenantContext

D = Decimal
TODAY = date(2026, 12, 3)
POLICY = quantities.Policy(D(100000), D(100000000), 730, 365, 10)
CONTEXT = TenantContext("synthetic", 1, "test")


@pytest.mark.parametrize("unit", ["NOS", "EA", "SET", "PCS", "UNT"])
def test_counts_are_whole_but_fractional_stock_shortfalls_round_up(unit: str) -> None:
    with pytest.raises(ValueError, match=f"whole number in {unit}"):
        POLICY.quantity("0.5", unit)
    assert POLICY.quantity("12.5000", "KGS") == D("12.5")
    assert purchase_quantity(D("0.5"), base_per_purchase_unit=D(1), moq=D(0), whole=POLICY.whole(unit)) == 1


def test_receipt_limit_accounts_for_prior_arrivals_and_whole_units() -> None:
    new = quantities.ReceiptLimit(D(20), D(0), D(5), "NOS", True)
    assert new.maximum == 21
    assert new.words == "At most 21 NOS can be received. 20 ordered plus 5% tolerance, 0 received so far."
    legacy = quantities.ReceiptLimit(D(20), D("1.1"), D(5), "NOS", True)
    assert (legacy.due, legacy.maximum) == (D("18.9"), D(19))
    partial_weight = quantities.ReceiptLimit(D("0.3333"), D(0), D(5), "KGS", False)
    assert partial_weight.maximum == D("0.3499")


@pytest.mark.parametrize(
    ("entry", "message"),
    [
        ("-3", "more than zero"),
        ("NaN", "must be a number"),
        ("0.00001", "4 decimal places"),
        ("9999999999999", "at most 100000"),
    ],
)
def test_quantity_limits_are_reported_in_words(entry: str, message: str) -> None:
    with pytest.raises(ValueError, match=message):
        POLICY.quantity(entry, "KGS")
    POLICY.line_value(D("100000000"))
    with pytest.raises(ValueError, match="at most"):
        POLICY.line_value(D("100000000.01"))


def test_the_business_date_and_settings_bound_the_document_dates() -> None:
    POLICY.invoice_date(date(2025, 12, 3), TODAY)
    POLICY.invoice_date(TODAY, TODAY)
    with pytest.raises(ValueError, match="cannot be before 03 Dec 2025"):
        POLICY.invoice_date(date(2025, 12, 2), TODAY)
    with pytest.raises(ValueError, match="cannot be after 03 Dec 2026"):
        POLICY.invoice_date(date(2026, 12, 4), TODAY)
    POLICY.need_by(date(2028, 12, 2), TODAY)
    with pytest.raises(ValueError, match="02 Dec 2028"):
        POLICY.need_by(date(2028, 12, 3), TODAY)


def test_gst_missing_is_its_own_block_and_quote_slabs_are_checked() -> None:
    header = matching.Header("regular", False, "invoice", None, D(0), None, frozenset({"supplier-gstin"}), None, None)
    assert matching.header_problem(header) == matching.GSTIN_MISSING
    quantities.gst_rate(D(18), [D(0), D(18)])
    with pytest.raises(ValueError, match="0%, 18%"):
        quantities.gst_rate(D(47), [D(0), D(18)])


@pytest.mark.parametrize("reason", ["x", "12345678901", "aaaaaaaaaa"])
def test_a_release_reason_needs_letter_content(reason: str) -> None:
    with pytest.raises(ValueError, match="at least 10 letters"):
        POLICY.release_reason(reason)
    POLICY.release_reason("Supplier agreed in writing.")


@pytest.mark.parametrize(
    ("call", "args", "message"),
    [
        (payment_api.propose, ({"window_days": "abc"},), "Payment window days must be a number."),
        (payment_api.request_advance, ("PO-1", {"pct": "abc"}), "Advance percentage must be a number."),
        (ui_api.approve_requisition, ("REQ-1", {"quantities": {"1": "NaN"}}), "Line 1 quantity must be a number."),
        (ui_api.enter_rfq_quote, ("RFQ-1", {"warranty_months": "two"}), "Warranty months must be a number."),
        (
            ui_api.enter_rfq_quote,
            ("RFQ-1", {"lines": [{"rfq_line_no": 1, "gst_rate": 18, "unit_price": 100, "delivery_days": "1.5"}]}),
            "Delivery days must be a whole number.",
        ),
    ],
)
def test_bad_number_returns_422_without_calling_the_write_service(call, args, message: str) -> None:
    db = Mock()
    with pytest.raises(HTTPException) as refusal:
        call(*args, db, CONTEXT)
    assert refusal.value.status_code == 422 and refusal.value.detail == message
    assert db.mock_calls == []


def test_a_large_request_uses_the_company_limit_before_writing(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(input_policy, "load", lambda _db: POLICY)
    db = Mock()
    with pytest.raises(HTTPException) as refusal:
        ui_api.create_requisition({"lines": [{"item_code": "ITEM", "qty": "9999999999999"}]}, db, CONTEXT)
    assert refusal.value.status_code == 422
    assert refusal.value.detail == "Line 1 quantity can be at most 100000."
    assert db.mock_calls == []
