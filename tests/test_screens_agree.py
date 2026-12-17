"""One fact, one source: the screens of the Buyer must not contradict each other.

Given, when and then in each test. The review company (Apex, populated) is the place the contradictions were found:
a request's History and the History of its order and quotation request must say who made them and when from the
audit log; an order's status, a request's requester and its approval must read the same in the list and on the record;
one price change from a supplier is one change for the buyer.
"""

from decimal import Decimal

import pytest
from sqlalchemy import text
from sqlalchemy.orm import Session
from test_orders import shop  # noqa: F401 - fixtures
from test_sourcing import Outbox, db, outbox  # noqa: F401 - fixtures
from test_supplier_confirmation import _sent

from p2p.orders import confirmation


def _price_ask(shop_: Session, po_no: str, price: str) -> list[int]:
    return confirmation.propose(
        shop_, shop_.info["slug"], po_no, [confirmation.Proposed("price", 1, price)], source="email",
        reason="Pig iron went up", actor=confirmation.supplier_actor("S1"),
    )  # fmt: skip


def test_the_same_price_asked_twice_is_one_change_for_the_buyer(shop: Session, outbox: Outbox) -> None:  # noqa: F811
    # given an order with the supplier and a price rise asked by email (a small one, within the automatic limit)
    po_no, _, _ = _sent(shop, outbox)
    old = Decimal(shop.execute(text("select unit_price from po_line where line_no = 1")).scalar_one())
    asked = str((old * Decimal("1.01")).quantize(Decimal("0.01")))
    (first,) = _price_ask(shop, po_no, asked)

    # when the same ask arrives again (the email read a second time, or the supplier writing twice, in other digits)
    with pytest.raises(confirmation.ConfirmationError, match="already with the buyer"):
        _price_ask(shop, po_no, asked + "0")

    # then the buyer has one change to decide, not two
    shop.rollback()
    assert shop.execute(text("select id from po_change")).scalars().all() == [first]
    assert shop.execute(text("select count(*) from task where kind = 'supplier_change'")).scalar_one() == 1

    # and once that change is decided, the supplier may ask for the same price again
    shop.execute(text("update po_change set status = 'rejected'"))
    shop.commit()
    assert len(_price_ask(shop, po_no, asked)) == 1
