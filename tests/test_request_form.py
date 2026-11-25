"""The New request screen: items and quantities typed on the screen become a draft demand entry, with no model involved.

A stocked item is asked of the store (one material request and the stock check proposed for it), exactly as the
plain-words intake does; a service or a thing the company does not stock is a draft purchase request at once. Nothing is
set aside and nothing is bought by raising it.
"""

from datetime import date
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.orm import Session
from test_intake_agent import _all, _asker, world  # noqa: F401 - fixtures
from test_orders import _headers, shop  # noqa: F401 - fixtures
from test_sourcing import Outbox, db, outbox  # noqa: F401 - fixtures

from p2p.agents import intake
from p2p.main import app
from p2p.requests import stock_check

client = TestClient(app)
TODAY = date(2026, 11, 6)
NEED = date(2026, 11, 20)
D = Decimal


def _mr(world: Session, no: str) -> object:
    world.rollback()
    return world.execute(
        text(
            "select source_kind, requested_by, department_code, location_code, need_by, priority, reason, order_no "
            "from material_request where no = :n"
        ),
        {"n": no},
    ).one()


def test_a_request_typed_on_the_screen_becomes_a_material_request_for_the_store(world: Session) -> None:  # noqa: F811
    result = intake.create_from_form(
        world,
        _asker(world),
        [("B1", Decimal(10)), ("F1", Decimal(2))],
        NEED,
        None,
        "For the line 3 repair",
        today=TODAY,
    )

    # then one material request is made for the person, at their place, with their reason, and no purchase request yet
    assert result.status == "drafted" and len(result.material_request_nos) == 1 and result.request_nos == []
    (mr,) = result.material_request_nos
    head = _mr(world, mr)
    assert (head.source_kind, head.requested_by, head.order_no) == ("manual", "U4", mr)
    assert (head.location_code, head.need_by, head.priority) == ("WH-BLR", NEED, "normal")
    assert "line 3 repair" in head.reason and "material request" in result.message
    lines = world.execute(
        text("select item_code, need_qty, uom from material_request_line where mr_no = :n order by item_code"),
        {"n": mr},
    ).all()
    assert [(row[0], row[1], row[2]) for row in lines] == [("B1", D("10.0000"), "NOS"), ("F1", D("2.0000"), "NOS")]
    need = world.execute(
        text("select requirement_kind, source_kind, status, demand_key from material_requirement order by item_code")
    ).all()
    assert [(r[0], r[1], r[2]) for r in need] == [("stock", "manual", "open")] * 2
    assert {r[3] for r in need} == {f"manual:{mr}:B1", f"manual:{mr}:F1"}

    audited = world.execute(
        text("select count(*) from audit_event where action = 'material_request.create' and entity_id = :n"), {"n": mr}
    ).scalar_one()
    assert audited == 1

    # the store is asked by itself; nothing is set aside, nothing is bought and nothing is sent for approval
    (check,) = stock_check.pending(world)
    assert check["mr_no"] == mr and len(check["lines"]) == 2
    assert world.execute(text("select sum(reserved_qty) from material_request_line")).scalar() == 0
    assert world.execute(text("select count(*) from request")).scalar_one() == 0


@pytest.mark.parametrize(
    ("lines", "need", "message"),
    [
        ([], NEED, "at least one item"),
        ([("NOPE", Decimal(1))], NEED, "no item NOPE"),
        ([("B1", Decimal(0))], NEED, "more than zero"),
        ([("B1", Decimal(1)), ("B1", Decimal(2))], NEED, "listed twice"),
        ([("B1", Decimal(1))], date(2026, 11, 1), "in the past"),
    ],
)
def test_a_form_that_makes_no_sense_is_refused_and_nothing_is_saved(
    world: Session,
    lines: list,
    need: date,
    message: str,  # noqa: F811
) -> None:
    before = world.execute(text("select count(*) from request")).scalar_one()
    material_before = world.execute(text("select count(*) from material_request")).scalar_one()

    with pytest.raises(intake.FormError, match=message):
        intake.create_from_form(world, _asker(world), lines, need, None, None, today=TODAY)

    assert world.execute(text("select count(*) from request")).scalar_one() == before
    assert world.execute(text("select count(*) from material_request")).scalar_one() == material_before


def test_the_screen_loads_the_catalogue_and_saves_through_the_api_for_people_who_may_raise_requests(
    world: Session,
    outbox: Outbox,  # noqa: F811
) -> None:
    slug = world.info["slug"]
    logins = _all(world)
    requester = _headers(slug, logins["keeper"], "Requester")
    buyer = _headers(slug, logins["buyer"], "Buyer")

    form = client.get("/api/requisition-form", headers=requester)
    assert form.status_code == 200
    body = form.json()
    assert {"B1", "F1"} <= {i["code"] for i in body["items"]} and body["locations"] and body["need_by"]
    assert "cost_centres" in body
    assert client.get("/api/requisition-form", headers=buyer).status_code == 403  # a buyer does not raise requests

    made = client.post(
        "/api/requisitions",
        json={"lines": [{"item_code": "B1", "qty": "4"}], "need_by": "2099-01-01", "reason": "spare"},
        headers=requester,
    )
    assert made.status_code == 200
    answer = made.json()
    assert answer["id"] is None and len(answer["material_request_nos"]) == 1
    head = _mr(world, answer["material_request_nos"][0])
    assert (head.requested_by, head.priority) == ("U4", "normal")
    # nothing to open on the Requests screen yet: the store checks the stock first
    assert all(row["id"] != answer["id"] for row in client.get("/api/requisitions", headers=requester).json())

    assert (
        client.post("/api/requisitions", json={"lines": "x", "need_by": "2099-01-01"}, headers=requester).status_code
        == 422
    )
    assert (
        client.post(
            "/api/requisitions", json={"lines": [{"item_code": "B1"}], "need_by": "2099-01-01"}, headers=requester
        ).status_code
        == 422
    )
    assert (
        client.post(
            "/api/requisitions",
            json={"lines": [{"item_code": "B1", "qty": "x"}], "need_by": "2099-01-01"},
            headers=requester,
        ).status_code
        == 422
    )
    refused = client.post(
        "/api/requisitions",
        json={"lines": [{"item_code": "NOPE", "qty": "1"}], "need_by": "2099-01-01"},
        headers=requester,
    )
    assert refused.status_code == 422 and "NOPE" in refused.json()["detail"]
    no_such = client.post(
        "/api/requisitions",
        json={"lines": [{"item_code": "B1", "qty": "1"}], "need_by": "2099-01-01", "cost_centre": "CC-NOPE"},
        headers=requester,
    )
    assert no_such.status_code == 422 and "cost centre" in no_such.json()["detail"]
    assert (
        client.post(
            "/api/requisitions",
            json={"lines": [{"item_code": "B1", "qty": "1"}], "need_by": "2099-01-01"},
            headers=buyer,
        ).status_code
        == 403
    )
    assert client.post("/api/requisitions", json={}).status_code == 401


def test_a_place_chosen_on_the_form_may_be_a_location_that_is_not_a_store_yet(world: Session) -> None:  # noqa: F811
    world.execute(
        text(
            "insert into location (code, name, type, state_code, is_stock_location) "
            "values ('PLT-NEW', 'Plant 2 (opening)', 'plant', '24', false)"
        )
    )
    world.commit()

    result = intake.create_from_form(world, _asker(world), [("B1", Decimal(1))], NEED, "PLT-NEW", None, today=TODAY)

    place = world.execute(
        text("select location_code from material_request where no = any(:n)"), {"n": result.material_request_nos}
    ).scalar_one()
    assert place == "PLT-NEW"
    with pytest.raises(intake.FormError, match="Choose where"):
        intake.create_from_form(world, _asker(world), [("B1", Decimal(1))], NEED, "NO-SUCH", None, today=TODAY)
