"""The order page names who sent the order: Autopilot only when Autopilot did it (L2-48)."""

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session
from test_dispatch import _approved_order
from test_orders import _headers, _logins, shop  # noqa: F401 - fixtures
from test_sourcing import Outbox, db, outbox  # noqa: F401 - fixtures

from p2p.agents import autopilot
from p2p.main import app
from p2p.orders import dispatch
from p2p.platform import sod

client = TestClient(app)


@pytest.mark.parametrize(
    ("actor", "sender", "issued_by_system"),
    [
        (dispatch.SERVICE, "System", False),  # a person approved it; the dispatch only carried out the send
        (autopilot.ACTOR, "Autopilot", True),
    ],
)
def test_given_an_order_approved_by_a_person_when_it_is_sent_then_the_page_names_the_real_sender(
    shop: Session,
    outbox: Outbox,
    actor: sod.Actor,
    sender: str,
    issued_by_system: bool,  # noqa: F811
) -> None:
    logins = _logins(shop)
    po_no = _approved_order(shop, logins)

    dispatch.send_po(shop, po_no, actor)

    page = client.get(
        f"/api/purchase-orders/{po_no}", headers=_headers(shop.info["slug"], logins["buyer"], "Buyer")
    ).json()
    assert page["record"]["sender"] == sender
    assert (page["record"]["sender"] == "Autopilot") is issued_by_system
