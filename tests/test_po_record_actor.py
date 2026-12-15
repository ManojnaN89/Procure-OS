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
from p2p.platform import sod, ui_api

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


@pytest.mark.parametrize(
    ("actor", "name"),
    [
        ("service:autopilot", "Autopilot"),
        ("service:autopilot-release", "Autopilot"),
        ("system:autopilot", "Autopilot"),
        ("rule:touchless_po v3", "Autopilot"),  # how a touchless order's issue is recorded
        ("rule:autopilot.request", "Autopilot"),
        ("rule:consolidation", "System"),  # another rule is not Autopilot
        ("rule:PO-TIER-1", "System"),
        ("agent:supplier_comms", "System"),
        ("agent:intake", "System"),
        ("service:dispatch", "System"),
        ("U03", "Asha Rao"),
        (None, None),
    ],
)
def test_the_order_page_reads_autopilot_only_for_autopilot_and_the_touchless_rule(
    actor: str | None, name: str | None
) -> None:
    class People:  # the page's name lookup: a person's code gives the name, a service reads "System"
        def __call__(self, who: object) -> str | None:
            return None if who in (None, "") else {"U03": "Asha Rao"}.get(str(who), str(who))

        def display(self, who: str | None) -> str | None:
            if who == "Asha Rao":
                return who
            return "System" if who and who.casefold().split(":", 1)[0] in {"system", "service", "policy"} else None

    assert ui_api._po_person(People(), actor) == name  # type: ignore[arg-type]

