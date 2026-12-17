"""A supplier's price change is never accepted automatically (owner, 9 Dec): whatever its size and however it comes in,
the buyer decides it; above the buyer's limit the approver does; an accepted change makes a new version.

Given, when and then in each test. The company's tolerance `supplier_price_pct` (the automatic rise) is 0 and
`supplier_price_buyer_pct` (what the buyer may accept alone) is 2.
"""

from datetime import timedelta
from decimal import Decimal

from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.orm import Session
from supplier_answer_support import answer
from test_orders import _headers, shop  # noqa: F401 - fixtures
from test_sourcing import Outbox, db, outbox  # noqa: F401 - fixtures
from test_supplier_agent import _handle, _placed, _reading
from test_supplier_confirmation import _price_rule, _sent

from p2p.invoices import tolerances
from p2p.main import app
from p2p.orders import confirmation

D = Decimal
client = TestClient(app)


def _everything_automatic(shop_: Session, po_no: str) -> None:
    """A previous paid price and a high Autopilot limit: every check the old automatic path asked for would pass."""
    shop_.execute(
        text("""
            insert into order_history (po_no, line_no, item_code, location_code, ordered_on, qty, uom, unit_price)
            select 'HIST-PRICE', 1, l.item_code, p.ship_to_location, date '2026-11-01', 10, l.uom, 100
            from po p join po_line l on l.po_no = p.no where p.no = :no
        """),
        {"no": po_no},
    )
    shop_.execute(text("update autopilot_policy_version set enabled = true, autopilot_limit = 1000000"))
    shop_.commit()


def _unchanged(shop_: Session) -> None:
    shop_.rollback()
    assert shop_.execute(text("select version, status from po")).one()[0] == 1
    assert shop_.execute(text("select unit_price from po_line")).scalar_one() == D("100.0000")


def test_a_half_percent_rise_by_the_signed_link_waits_for_the_buyer(shop: Session, outbox: Outbox) -> None:  # noqa: F811
    # given an order with the supplier, every Autopilot check passing, and the company's automatic limit at zero
    po_no, _, token = _sent(shop, outbox)
    _everything_automatic(shop, po_no)
    assert confirmation.price_tolerance(shop) == D(0)

    # when the supplier asks for a half percent more from the link
    done = answer(client, outbox.sent, token, {"action": "change", "price_1": "100.50"})

    # then the order is unchanged and the change is the buyer's to decide
    assert done.status_code == 200
    _unchanged(shop)
    status, within = shop.execute(text("select status, within_tolerance from po_change")).one()
    assert (status, within) == ("proposed", True)  # within what the buyer may accept alone, but not accepted by itself
    assert shop.execute(text("select count(*) from task where kind = 'supplier_change'")).scalar_one() == 1


def test_a_half_percent_rise_by_email_waits_for_the_buyer(shop: Session, outbox: Outbox) -> None:  # noqa: F811
    # given an order with the supplier and the agent allowed to apply small changes
    po_no = _placed(shop)

    # when the supplier's email asks for a half percent more
    done, _ = _handle(
        shop, po_no, "Steel prices have risen. New price Rs 100.50 per piece instead of Rs 100.",
        _reading("price_change", old_price=D(100), new_price=D("100.50")),
    )  # fmt: skip

    # then it is a task for the buyer and a proposed change; nothing on the order moved
    assert done is not None and done.status == "task"
    _unchanged(shop)
    assert shop.execute(text("select status from po_change")).scalar_one() == "proposed"


def test_the_buyer_accepting_a_small_rise_makes_a_new_version_and_it_is_judged_under_the_version_it_used(
    shop: Session, outbox: Outbox  # noqa: F811
) -> None:  # fmt: skip
    # given a half percent rise asked from the link, and the tolerance version in force when it was asked
    po_no, logins, token = _sent(shop, outbox)
    answer(client, outbox.sent, token, {"action": "change", "price_1": "100.50"})
    shop.rollback()
    change_id = shop.execute(text("select id from po_change")).scalar_one()
    asked_under = tolerances.in_force(shop, confirmation.business_today())

    # when the buyer accepts it
    done = client.post(
        f"/api/supplier-changes/{change_id}/decide", json={"accept": True},
        headers=_headers(shop.info["slug"], logins["buyer"], "Buyer"),
    )  # fmt: skip

    # then the order has a new version at the new price, decided by the buyer, and the rule used is on record
    assert done.status_code == 200 and done.json()["version"] == 2
    shop.rollback()
    assert shop.execute(text("select unit_price from po_line")).scalar_one() == D("100.5000")
    assert shop.execute(text("select status, decided_by from po_change")).one()[0] == "accepted"
    assert shop.execute(text("select count(*) from proposal where action = 'po.supplier_price'")).scalar_one() == 0

    # and a later tolerance version does not change what that decision rested on
    today = confirmation.business_today()
    tolerances.save_changes(
        shop, confirmation.supplier_actor("S1"), {("supplier_price_buyer_pct", "ANY"): "5"},
        effective_from=today + timedelta(days=1), today=today,
    )  # fmt: skip
    assert tolerances.of_version(shop, asked_under.version).rows == asked_under.rows
    shop.rollback()
    used = shop.execute(
        text("select reason, rule_version from audit_event where entity = 'po' and entity_id = :n order by id"),
        {"n": po_no},
    ).all()
    assert any(asked_under.label in str(reason or "") or rule == asked_under.label for reason, rule in used)


def test_a_five_percent_rise_is_the_buyers_too_and_the_orders_own_approval_follows(
    shop: Session, outbox: Outbox  # noqa: F811
) -> None:  # fmt: skip
    # given an order and the price variance rule naming the approver
    _price_rule(shop)
    po_no, logins, token = _sent(shop, outbox)

    # when the supplier asks for 5% more from the link
    answer(client, outbox.sent, token, {"action": "change", "price_1": "105.00"})

    # then it waits for the buyer (one task naming the order), not the approver, and the price stays
    shop.rollback()
    assert shop.execute(text("select status from po_change")).scalar_one() == "proposed"
    assert (
        shop.execute(text("select assignee from task where kind = 'supplier_change'")).scalar_one() == logins["buyer"]
    )
    assert shop.execute(text("select count(*) from proposal where action = 'po.supplier_price'")).scalar_one() == 0
    _unchanged(shop)

    # and when the buyer accepts, a new version is made that goes through the order's normal approval
    change_id = shop.execute(text("select id from po_change")).scalar_one()
    done = client.post(
        f"/api/supplier-changes/{change_id}/decide", json={"accept": True},
        headers=_headers(shop.info["slug"], logins["buyer"], "Buyer"),
    )  # fmt: skip
    assert done.status_code == 200 and done.json()["version"] == 2
    shop.rollback()
    assert shop.execute(text("select status from po")).scalar_one() == "submitted"


def test_a_price_ask_proposed_by_hand_and_then_read_from_its_email_is_one_change_and_one_task(
    shop: Session, outbox: Outbox  # noqa: F811
) -> None:  # fmt: skip
    # given an order, and the supplier's price ask already proposed once (as when a case is made, or the buyer entered it)
    po_no = _placed(shop)
    confirmation.propose(
        shop, shop.info["slug"], po_no, [confirmation.Proposed("price", 1, "100.50")], source="email",
        reason="Steel prices have risen", actor=confirmation.supplier_actor("S1"),
    )  # fmt: skip

    # when the agent then reads the same ask in the supplier's email
    done, _ = _handle(
        shop, po_no, "Steel prices have risen. New price Rs 100.50 per piece instead of Rs 100.",
        _reading("price_change", old_price=D(100), new_price=D("100.50")),
    )  # fmt: skip

    # then the buyer has one change and one task for it, not two
    assert done is not None and done.status == "noted"
    shop.rollback()
    assert shop.execute(text("select count(*) from po_change")).scalar_one() == 1
    assert shop.execute(text("select count(*) from task where kind = 'supplier_change'")).scalar_one() == 1


def test_a_three_percent_lower_price_by_link_waits_for_the_buyer(shop: Session, outbox: Outbox) -> None:  # noqa: F811
    # given an order with the supplier, every check the old automatic path asked for passing
    po_no, logins, token = _sent(shop, outbox)
    _everything_automatic(shop, po_no)

    # when the supplier offers a lower price (3% less) from the link
    done = answer(client, outbox.sent, token, {"action": "change", "price_1": "97.00"})

    # then nothing is applied: the order is unchanged and the buyer has one task to accept it
    assert done.status_code == 200
    _unchanged(shop)
    assert shop.execute(text("select status from po_change")).scalar_one() == "proposed"
    assert (
        shop.execute(text("select assignee from task where kind = 'supplier_change'")).scalar_one() == logins["buyer"]
    )
    # and the buyer accepts it in one step: a new version at the lower price
    change_id = shop.execute(text("select id from po_change")).scalar_one()
    accepted = client.post(
        f"/api/supplier-changes/{change_id}/decide", json={"accept": True},
        headers=_headers(shop.info["slug"], logins["buyer"], "Buyer"),
    )  # fmt: skip
    assert accepted.status_code == 200 and accepted.json()["version"] == 2
    shop.rollback()
    assert shop.execute(text("select unit_price from po_line")).scalar_one() == D("97.0000")


def test_a_three_percent_lower_price_by_email_waits_for_the_buyer(shop: Session, outbox: Outbox) -> None:  # noqa: F811
    # given an order with the supplier and the agent allowed to apply small changes
    po_no = _placed(shop)

    # when the supplier's email offers 3% less
    done, _ = _handle(
        shop, po_no, "We can lower the price to Rs 97 per piece instead of Rs 100.",
        _reading("price_change", old_price=D(100), new_price=D("97")),
    )  # fmt: skip

    # then it is a task and a proposed change for the buyer; nothing on the order moved
    assert done is not None and done.status == "task"
    _unchanged(shop)
    assert shop.execute(text("select status from po_change")).scalar_one() == "proposed"
