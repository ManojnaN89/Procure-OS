"""A confirmed shortage nobody can price: the person's click makes (or opens) the purchase request itself.

Worked on Apex Pumps with a stocked seal that has no contract, no purchase and no standard price. The store check cannot
estimate it, so it raises nothing by itself; Create request on the Shortages page does, once.
"""

from datetime import date
from decimal import Decimal

from fastapi.testclient import TestClient
from sqlalchemy import text
from stock_check_support import confirm_all
from test_material_requests import Apex, apex, company  # noqa: F401 - fixtures

from p2p.agents import intake
from p2p.formulas.calendar import business_today
from p2p.main import app

client = TestClient(app)
D = Decimal
PLANT = "PLT-CKN"
NEED = date(2026, 12, 20)
ITEM = "RM-99"


def _an_item_with_no_price(apex: Apex) -> None:
    apex.db.execute(text("create temp table fx_item as select * from item where code = 'RM-07'"))
    apex.db.execute(
        text("update fx_item set code = :c, name = 'Seal with no price', standard_price = null"), {"c": ITEM}
    )
    apex.db.execute(text("insert into item select * from fx_item"))
    apex.db.commit()


def _requests(apex: Apex) -> list[str]:
    return [r for (r,) in apex.db.execute(text("select no from request order by no"))]


def test_a_confirmed_shortage_with_no_price_gets_one_purchase_request_however_often_create_request_is_pressed(
    apex: Apex,
) -> None:
    # given a confirmed store check whose shortfall has nothing to estimate it with, so nothing was raised by itself
    _an_item_with_no_price(apex)
    made = intake.create_from_form(
        apex.db, apex.uid("production"), [(ITEM, D(40))], NEED, PLANT, "Seals for the new pump", today=business_today()
    )
    (mr,) = made.material_request_nos
    confirm_all(apex.db, tenant=apex.slug)
    assert _requests(apex) == []
    headers = apex.headers("production", "Requester")

    # when the requester presses Create request on the shortage
    first = client.post("/api/shortages/request", json={"mr_no": mr, "item_code": ITEM}, headers=headers)

    # then one purchase request is made for the 40, with its estimate left blank and the approver told
    assert first.status_code == 200, first.text
    body = first.json()
    assert body["created"] is True and body["unpriced"] is True
    (no,) = _requests(apex)
    assert body["request_no"] == no
    line = apex.db.execute(
        text("select qty, est_price, est_source, status from request_line where request_no = :n"), {"n": no}
    ).one()
    assert (line.qty, line.est_price, line.est_source) == (D(40), None, None)
    reason = apex.db.execute(text("select route_reason from approval_step where request_no = :n"), {"n": no}).scalar()
    assert "no estimated price" in str(reason)

    # and a second press opens the same request: no second purchase request and no new material request
    second = client.post("/api/shortages/request", json={"mr_no": mr, "item_code": ITEM}, headers=headers)
    assert second.status_code == 200, second.text
    assert second.json()["request_no"] == no and second.json()["created"] is False
    assert _requests(apex) == [no]
    assert apex.db.execute(text("select count(*) from material_request")).scalar_one() == 1


def test_create_request_on_a_shortage_that_does_not_exist_is_refused(apex: Apex) -> None:
    refused = client.post(
        "/api/shortages/request",
        json={"mr_no": "MR-NONE", "item_code": ITEM},
        headers=apex.headers("production", "Requester"),
    )
    assert refused.status_code == 404
