"""Negotiation rounds across items: the age of the last price paid, a reply that came late, one message a supplier with
every item asked of it, an item never bought, and terms a supplier changes in a round."""

from datetime import date, timedelta
from decimal import Decimal

import pytest
from sqlalchemy import text
from sqlalchemy.orm import Session
from test_negotiation_brief import _history
from test_orders import TODAY, _quote, _sent_rfq, shop  # noqa: F401 - fixture
from test_sourcing import Outbox, db, outbox  # noqa: F401 - fixtures

from p2p.formulas import negotiation as fig
from p2p.sourcing import negotiation_map

D = Decimal


# ---- the age of the last price paid ---------------------------------------------------------------------------------


@pytest.mark.parametrize(("age", "old"), [(0, False), (89, False), (90, False), (91, True), (400, True)])
def test_a_last_price_is_old_after_ninety_days_and_not_on_the_ninetieth(age: int, old: bool) -> None:
    assert fig.aged(age, 90) is old


@pytest.mark.parametrize(("value", "days"), [(None, 90), ("", 90), ("120", 120), ("0", 90), ("-5", 90), ("abc", 90)])
def test_the_age_limit_is_the_company_setting_and_a_bad_value_falls_back_to_ninety(
    value: str | None, days: int
) -> None:
    assert fig.last_paid_max_days(value) == days


def test_the_age_counts_whole_days_from_the_order_to_today() -> None:
    assert fig.last_paid_age(date(2026, 8, 8), TODAY) == 90
    assert fig.last_paid_age(TODAY, TODAY) == 0


def _aged_world(shop: Session, outbox: Outbox, days: int) -> dict:  # noqa: F811
    _, rfq = _sent_rfq(shop, outbox, lines=[("B", "2000", None, "C1")])
    _history(shop, "150.00", TODAY - timedelta(days=days))
    for supplier, price in (("S1", "180"), ("S2", "190")):
        _quote(shop, rfq, supplier, price)
    shop.commit()
    (item,) = negotiation_map.build(shop, rfq, TODAY, can_send=True)["items"]
    return item


@pytest.mark.parametrize(("days", "old"), [(90, False), (91, True)])
def test_the_tab_flags_a_last_price_older_than_ninety_days_and_changes_no_price(
    shop: Session, outbox: Outbox, days: int, old: bool  # noqa: F811
) -> None:
    # Given the last price paid for 150.00 was paid 90 or 91 days ago
    item = _aged_world(shop, outbox, days)

    # Then only the flag differs: the figures stand
    assert item["last_paid"]["age_days"] == days and item["last_paid"]["aged"] is old
    assert item["last_paid"]["max_days"] == 90
    assert (item["plan"]["ask"], item["plan"]["target"], item["plan"]["walk_away"]) == ("150.00", "153.00", "157.50")


def test_the_age_limit_follows_the_company_setting(shop: Session, outbox: Outbox) -> None:  # noqa: F811
    shop.execute(text("update org_setting set value = '30' where key = 'negotiation_last_paid_max_days'"))
    item = _aged_world(shop, outbox, 31)
    assert item["last_paid"]["aged"] is True and item["last_paid"]["max_days"] == 30
