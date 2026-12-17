from decimal import Decimal

from p2p.formulas.money import format_compact_inr


def test_an_amount_under_a_thousand_is_shown_in_full() -> None:
    assert format_compact_inr("999") == "₹999"
    assert format_compact_inr("48.5") == "₹48.5"
    assert format_compact_inr("0") == "₹0"


def test_thousands_lakhs_and_crores_take_up_to_two_decimals_with_trailing_zeros_dropped() -> None:
    assert format_compact_inr("1000") == "₹1 K"
    assert format_compact_inr("48600") == "₹48.6 K"
    assert format_compact_inr("100000") == "₹1 L"
    assert format_compact_inr("133487.50") == "₹1.33 L"
    assert format_compact_inr("24000000") == "₹2.4 Cr"


def test_an_amount_that_rounds_up_to_the_next_unit_moves_to_it() -> None:
    assert format_compact_inr("99999") == "₹1 L"
    assert format_compact_inr(Decimal("9999500")) == "₹1 Cr"


def test_a_negative_amount_keeps_its_sign() -> None:
    assert format_compact_inr("-2000") == "−₹2 K"
