from datetime import date, timedelta
from decimal import Decimal

from p2p.formulas.estimate import Purchase, estimated_price

D = Decimal
AS_OF = date(2024, 2, 29)


def test_a_contract_price_takes_precedence_over_a_recent_purchase() -> None:
    purchase = Purchase(D(80), D(1), "PO-1", AS_OF)

    estimate = estimated_price((D(70), "CNT-1"), [purchase], D(90), as_of=AS_OF)

    assert estimate is not None
    assert (str(estimate.price), estimate.source) == ("70.00", "contract CNT-1")


def test_a_purchase_exactly_ninety_days_old_sets_the_last_paid_estimate() -> None:
    purchases = [
        Purchase(D(100), D(1), "PO-1", AS_OF - timedelta(days=90)),
        Purchase(D(50), D(9), "PO-2", AS_OF - timedelta(days=91)),
        Purchase(D(40), D(1), "PO-3", AS_OF + timedelta(days=1)),
    ]

    estimate = estimated_price(None, purchases, D(90), as_of=AS_OF)

    assert estimate is not None
    assert (str(estimate.price), estimate.source) == ("100.00", "last price paid on PO-1")


def test_a_purchase_ninety_one_days_old_uses_the_quantity_weighted_average() -> None:
    purchases = [
        Purchase(D("100.00"), D("1"), "PO-1", AS_OF - timedelta(days=91)),
        Purchase(D("33.34"), D("3"), "PO-2", date(2023, 2, 28)),
        Purchase(D("500.00"), D("8"), "PO-3", date(2023, 2, 27)),
    ]

    estimate = estimated_price(None, purchases, D(90), as_of=AS_OF)

    assert estimate is not None
    assert (str(estimate.price), estimate.source) == ("50.01", "average_paid")


def test_no_purchases_in_twelve_calendar_months_falls_back_to_standard_price() -> None:
    purchase = Purchase(D(100), D(1), "PO-1", date(2023, 2, 27))

    estimate = estimated_price(None, [purchase], D(90), as_of=AS_OF)

    assert estimate is not None
    assert (str(estimate.price), estimate.source) == ("90.00", "standard price")


def test_the_configured_lookbacks_change_which_price_is_used() -> None:
    purchases = [Purchase(D(100), D(1), "PO-1", AS_OF - timedelta(days=91))]

    recent = estimated_price(None, purchases, D(90), as_of=AS_OF, last_paid_days=91)
    standard = estimated_price(None, purchases, D(90), as_of=AS_OF, average_paid_months=2)

    assert recent is not None and recent.source == "last price paid on PO-1"
    assert standard is not None and standard.source == "standard price"


def test_zero_prices_do_not_supply_an_estimate() -> None:
    purchases = [Purchase(D(0), D(1), "PO-1", AS_OF)]

    assert estimated_price((D(0), "CNT-1"), purchases, D(0), as_of=AS_OF) is None
    assert estimated_price(None, [], None, as_of=AS_OF) is None
