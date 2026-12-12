"""Setting bounds are exact numbers: a half-day bound is 0.5 exactly, and the page still receives plain numbers."""

from decimal import Decimal as D

import pytest
from fastapi.encoders import jsonable_encoder

from p2p.mrp import release_guard
from p2p.platform import setup_api


def test_setting_bounds_are_exact_numbers_and_still_sent_as_numbers() -> None:
    # Given the settings the policies page offers, then no bound is a float, and the page still receives numbers
    bounds = [b for spec in setup_api.POLICIES.values() for b in spec[5:7] if b is not None]
    bounds += [b for spec in setup_api.TOLERANCES.values() for b in spec[2:4] if b is not None]
    bounds += [b for spec in release_guard.POLICIES.values() for b in spec[5:7] if b is not None]
    assert bounds and not [b for b in bounds if isinstance(b, float)]
    reminder = setup_api.POLICIES["approval_reminder_days"]
    assert jsonable_encoder({"min": reminder[5], "max": reminder[6]}) == {"min": 0.5, "max": 30}


def test_a_setting_below_its_half_day_bound_is_refused_and_the_bound_reads_plainly() -> None:
    with pytest.raises(Exception, match="cannot be below 0.5"):
        setup_api._validate("decimal", "0.4", D("0.5"), 30, (), "Remind after")
    assert setup_api._validate("decimal", "0.5", D("0.5"), 30, (), "Remind after") == "0.5"
