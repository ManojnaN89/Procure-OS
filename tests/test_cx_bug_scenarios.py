from decimal import Decimal
from unittest.mock import Mock

import pytest

from p2p.formulas.comparison import landed_cost
from p2p.formulas.orders import quote_tax
from p2p.formulas.selection import total_cost
from p2p.orders.document import payment_summary
from p2p.platform import supplier_portal_api
from p2p.suppliers import portal, portal_quotes

D = Decimal


@pytest.mark.parametrize(
    ("charge", "rate", "tax"),
    [
        ("0", "18", "180.00"),
        ("1500", "18", "450.00"),
        ("1500", "0", "0.00"),
        ("0.09", "5", "50.00"),
        ("0.10", "5", "50.01"),
    ],
)
def test_quote_charges_are_taxed_to_the_paisa_and_credit_changes_the_compared_cost(
    charge: str, rate: str, tax: str
) -> None:
    # Given a line worth 1,000 before GST.
    value, freight = D("1000"), D(charge)
    # When freight is taxed at the line rate.
    landed = landed_cost(value, freight, D(rate))
    # Then the total includes GST and recoverable GST is excluded from the comparison.
    assert landed.tax == D(tax)
    assert landed.total == total_cost(value, freight, landed.tax, False)
    assert total_cost(value, freight, landed.tax, True) == value + freight


def test_a_stored_charge_rate_overrides_the_goods_rate_including_zero() -> None:
    # Given goods taxed at 18% and a charge with its own rate.
    # When the line and charge are taxed together, the explicit rate governs the charge.
    assert quote_tax(D("1000"), D("1500"), D("18"), charge_gst_rate=D("5")) == D("255.00")
    assert quote_tax(D("1000"), D("1500"), D("18"), charge_gst_rate=D("0")) == D("180.00")


@pytest.mark.parametrize(
    ("freight_included", "subtotal", "gst", "total"),
    [(False, "3500.00", "402.50", "3902.50"), (True, "2000.00", "230.00", "2230.00")],
)
def test_portal_preview_taxes_separate_freight_at_each_quoted_line_rate(
    monkeypatch: pytest.MonkeyPatch, freight_included: bool, subtotal: str, gst: str, total: str
) -> None:
    # Given an open invitation with two equally priced lines at different GST rates.
    monkeypatch.setattr(portal, "rfq_row", lambda *_: {"revision": 1})
    monkeypatch.setattr(portal, "_rfq_open", lambda *_: True)
    monkeypatch.setattr(portal_quotes, "validate_offer", lambda *_: None)
    offer = supplier_portal_api.NewQuote(
        rfq_revision=1,
        freight_included=freight_included,
        freight=D("1500"),
        lines=[
            portal_quotes.Line(
                line_no=no, qty=D("1"), unit_price=D("1000"), currency="INR", gst_rate=D(rate), price_includes_gst=False
            )
            for no, rate in [(1, "18"), (2, "5")]
        ],
    )
    # When the supplier previews its total.
    figures = supplier_portal_api.quote_preview("RFQ-1", offer, Mock())
    # Then the preview includes each line's share of separate freight and the GST on it.
    assert figures["subtotal_with_freight"] == subtotal
    assert figures["gst"] == gst
    assert figures["total"] == figures["total_with_freight"] == total


def test_immediate_supplier_terms_describe_payment_without_a_zero_day_deadline() -> None:
    # Given immediate invoice terms and a zero-day MSME deadline.
    summary = payment_summary(
        {"payment_terms": "Immediate on receipt of invoice", "payment_days": 0, "msme_days": 0, "msme_agreement": None}
    )
    # Then the acceptance wording describes each trigger.
    assert summary == (
        "Immediate on receipt of invoice, subject to payment on acceptance or deemed acceptance "
        "under section 15 of the MSMED Act."
    )
