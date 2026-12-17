"""Quantities for counted items round up after conversion to the stock unit."""

from decimal import Decimal

import pytest

from p2p.formulas.combining import combined_quantity
from p2p.formulas.replenishment import purchase_quantity
from p2p.mrp import quantities
from p2p.requests.demand_files import Reference

D = Decimal


@pytest.mark.parametrize("unit", ["NOS", "SET", "EA"])
@pytest.mark.parametrize(("value", "expected"), [("0", "0"), ("0.0001", "1"), ("12", "12"), ("12.0001", "13")])
def test_counted_quantities_are_rounded_up_at_the_integer_boundary(unit: str, value: str, expected: str) -> None:
    assert quantities.round_up(D(value), quantities.whole_numbers_only(unit)) == D(expected)


def test_base_unit_flags_preserve_lengths_and_apply_after_conversion() -> None:
    ref = Reference(
        items={"GASKET": (True, "MTR"), "FIXINGS": (True, "EA"), "SPECIAL": (True, "NOS")},
        factors={("FIXINGS", "BOX"): D("0.5")},
        locations={"PLANT"},
        default_location="PLANT",
        item_attributes={"SPECIAL": '{"whole_numbers_only":false}'},
    )
    assert ref.base_qty("GASKET", "MTR", D("12.36")) == D("12.36")
    assert ref.base_qty("FIXINGS", "BOX", D(3)) == D(2)
    assert ref.base_qty("SPECIAL", "NOS", D("12.36")) == D("12.36")
    assert quantities.whole_numbers_only("KGS", '{"whole_numbers_only":true}')
    assert not quantities.whole_numbers_only("KGS", "old free text")


def test_whole_packs_can_also_honour_fractional_lot_steps() -> None:
    assert quantities.whole_pack(D("0.0001"), None) == D(1)
    assert quantities.whole_pack(D("0.1"), D("2.5")) == D(5)
    assert quantities.whole_pack(D("0.3"), None) == D(3)


def test_counted_shortfalls_round_after_combining_and_keep_the_purchase_pack() -> None:
    assert combined_quantity([D("0.1"), D("0.2")], base_per_purchase_unit=D(1), moq=D(0), whole=True) == D(1)
    assert purchase_quantity(D("4.1"), base_per_purchase_unit=D(1), moq=D("5.1"), whole=True) == D(6)
    assert purchase_quantity(D("4.1"), base_per_purchase_unit=D(1), moq=D(0)) == D("4.1")
    assert purchase_quantity(D("5.1"), base_per_purchase_unit=D("2.5"), moq=D(0), whole=True) == D(4)
    assert quantities.round_purchase(D("1.51"), D(10), True) == D("1.6")
