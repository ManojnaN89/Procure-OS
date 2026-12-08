from decimal import Decimal

from p2p.formulas.savings import SavingLine, is_reference, line_saving, net_savings

D = Decimal


def line(
    ref: str | None, price: str, qty: str, source: str | None = "contract CNT-1", cancelled: bool = False
) -> SavingLine:
    return SavingLine(D(ref) if ref is not None else None, D(price), D(qty), source, cancelled)


def test_a_price_below_the_contract_rate_saves_the_difference_on_what_was_received() -> None:
    assert line_saving(line("450", "440", "260")) == D("2600.00")


def test_a_price_above_the_last_price_paid_counts_against_the_total() -> None:
    lines = [line("889", "905", "125", "last price paid PO-1"), line("100", "90", "10", "contract CNT-2")]

    assert line_saving(lines[0]) == D("-2000.00")
    assert net_savings(lines) == D("-1900.00")


def test_a_line_with_nothing_received_saves_nothing() -> None:
    assert line_saving(line("450", "400", "0")) == D("0.00")


def test_a_standard_price_reference_is_left_out() -> None:
    assert line_saving(line("450", "400", "10", "standard price")) == D("0.00")
    assert line_saving(line("450", "400", "10", None)) == D("0.00")


def test_a_cancelled_line_and_a_line_without_a_reference_price_are_left_out() -> None:
    assert line_saving(line("450", "400", "10", cancelled=True)) == D("0.00")
    assert line_saving(line(None, "400", "10")) == D("0.00")


def test_the_saving_of_each_line_is_rounded_to_the_paisa_half_up() -> None:
    assert line_saving(line("10.0000", "9.9999", "0.5")) == D("0.00")
    assert line_saving(line("10.0100", "10.0000", "0.5")) == D("0.01")


def test_only_a_contract_price_or_the_last_price_paid_is_a_reference() -> None:
    assert is_reference("contract CNT-0001")
    assert is_reference("last price paid PO-9")
    assert not is_reference("standard price")
    assert not is_reference("contractor quote")
    assert not is_reference("")
