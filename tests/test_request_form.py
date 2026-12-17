"""The New request screen: items and quantities typed on the screen become a draft demand entry, with no model involved.

A stocked item is asked of the store (one material request and the stock check proposed for it), exactly as the
plain-words intake does; a service or a thing the company does not stock is a draft purchase request at once. Nothing is
set aside and nothing is bought by raising it.
"""

from datetime import date, timedelta
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.orm import Session
from test_intake_agent import _all, _asker, world  # noqa: F401 - fixtures
from test_orders import _headers, shop  # noqa: F401 - fixtures
from test_sourcing import Outbox, db, outbox  # noqa: F401 - fixtures

from p2p.agents import intake
from p2p.formulas.calendar import business_today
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
        ([("B1", Decimal(1))], date(2026, 11, 1), "Needed by must be between"),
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
        json={
            "lines": [{"item_code": "B1", "qty": "4"}],
            "need_by": (business_today() + timedelta(days=7)).isoformat(),
            "reason": "spare",
        },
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
        client.post(
            "/api/requisitions",
            json={"lines": "x", "need_by": (business_today() + timedelta(days=7)).isoformat()},
            headers=requester,
        ).status_code
        == 422
    )
    assert (
        client.post(
            "/api/requisitions",
            json={"lines": [{"item_code": "B1"}], "need_by": (business_today() + timedelta(days=7)).isoformat()},
            headers=requester,
        ).status_code
        == 422
    )
    assert (
        client.post(
            "/api/requisitions",
            json={
                "lines": [{"item_code": "B1", "qty": "x"}],
                "need_by": (business_today() + timedelta(days=7)).isoformat(),
            },
            headers=requester,
        ).status_code
        == 422
    )
    refused = client.post(
        "/api/requisitions",
        json={
            "lines": [{"item_code": "NOPE", "qty": "1"}],
            "need_by": (business_today() + timedelta(days=7)).isoformat(),
        },
        headers=requester,
    )
    assert refused.status_code == 422 and "NOPE" in refused.json()["detail"]
    no_such = client.post(
        "/api/requisitions",
        json={
            "lines": [{"item_code": "B1", "qty": "1"}],
            "need_by": (business_today() + timedelta(days=7)).isoformat(),
            "cost_centre": "CC-NOPE",
        },
        headers=requester,
    )
    assert no_such.status_code == 422 and "cost centre" in no_such.json()["detail"]
    assert (
        client.post(
            "/api/requisitions",
            json={
                "lines": [{"item_code": "B1", "qty": "1"}],
                "need_by": (business_today() + timedelta(days=7)).isoformat(),
            },
            headers=buyer,
        ).status_code
        == 403
    )
    assert client.post("/api/requisitions", json={}).status_code == 401


def test_the_estimate_and_direct_draft_refuse_fractional_pieces_but_keep_fractional_length(world: Session) -> None:
    world.execute(text("update item set stocked = false where code in ('B1', 'F1')"))
    world.execute(text("update item set base_uom = 'MTR', purchase_uom = 'MTR' where code = 'F1'"))
    world.commit()
    headers = _headers(world.info["slug"], _asker(world), "Requester")
    estimate = client.get(
        "/api/requisition-form/estimate",
        params={"location": "WH-BLR", "lines": ["B1:12.36", "F1:12.36"]},
        headers=headers,
    )
    assert estimate.status_code == 200, estimate.text
    by_code = {row["code"]: row for row in estimate.json()["lines"]}
    assert "whole number" in by_code["B1"]["warning"]
    assert by_code["F1"]["qty"] == "12.36" and by_code["F1"]["warning"] is None

    bad = client.post(
        "/api/requisitions",
        headers=headers,
        json={"lines": [{"item_code": "B1", "qty": "12.36"}], "need_by": business_today().isoformat()},
    )
    assert bad.status_code == 422 and "whole number" in bad.json()["detail"]
    result = client.post(
        "/api/requisitions",
        headers=headers,
        json={
            "lines": [{"item_code": "B1", "qty": "13"}, {"item_code": "F1", "qty": "12.36"}],
            "need_by": (business_today() + timedelta(days=7)).isoformat(),
        },
    )
    assert result.status_code == 200, result.text
    saved = world.execute(text("select item_code, qty, base_qty from request_line order by item_code")).all()
    assert saved == [("B1", D(13), D(13)), ("F1", D("12.36"), D("12.36"))]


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


def test_the_catalogue_estimate_and_create_refuse_items_made_in_house(world: Session) -> None:
    world.execute(text("update item set stocked = false, make_or_buy = 'make' where code = 'B1'"))
    world.execute(text("update item set stocked = false, kind = 'finished_goods' where code = 'B2'"))
    world.commit()
    headers = _headers(world.info["slug"], _asker(world), "Requester")
    form = client.get("/api/requisition-form", headers=headers)
    assert form.status_code == 200
    codes = {item["code"] for item in form.json()["items"]}
    assert "F1" in codes and codes.isdisjoint({"B1", "B2"})

    for code in ("B1", "B2"):
        estimate = client.get(
            "/api/requisition-form/estimate", params={"location": "WH-BLR", "lines": [f"{code}:1"]}, headers=headers
        )
        saved = client.post(
            "/api/requisitions",
            headers=headers,
            json={
                "lines": [{"item_code": code, "qty": "1"}],
                "need_by": (business_today() + timedelta(days=7)).isoformat(),
            },
        )
        assert estimate.status_code == saved.status_code == 422
        assert estimate.json()["detail"] == saved.json()["detail"]
        assert f"({code}) is made in-house. Ask Planning" in saved.json()["detail"]
    assert world.execute(text("select count(*) from request")).scalar_one() == 0


def test_the_form_lists_only_usable_department_centres_and_applies_its_default(world: Session) -> None:
    requester = _asker(world)
    world.execute(text("insert into location (code, name) values ('WH-OTHER', 'Other store')"))
    world.execute(text("delete from cost_centre where code = 'CC-LOG'"))  # this test lays out its own centres
    world.execute(
        text("""
        insert into cost_centre (code, name, department_code, location_code, active) values
            ('CC-LOG', 'Stores default', 'LOG', 'WH-BLR', true),
            ('CC-A', 'Stores maintenance', 'LOG', 'WH-BLR', true),
            ('CC-FIN', 'Finance', 'FIN', 'WH-BLR', true),
            ('CC-INACTIVE', 'Closed', 'LOG', 'WH-BLR', false),
            ('CC-OTHER', 'Other site', 'LOG', 'WH-OTHER', true)
    """)
    )
    world.execute(
        text("update user_role set scope_department = 'LOG', scope_location = 'WH-BLR' where user_id = :u"),
        {"u": requester},
    )
    world.execute(text("update item set stocked = false where code = 'B1'"))
    world.commit()
    headers = _headers(world.info["slug"], requester, "Requester")
    form = client.get("/api/requisition-form", headers=headers)
    assert form.status_code == 200
    assert {centre["code"] for centre in form.json()["cost_centres"]} == {"CC-A", "CC-LOG"}
    payload = {
        "location": "WH-BLR",
        "need_by": (business_today() + timedelta(days=7)).isoformat(),
        "reason": "Repair the press",
        "lines": [{"item_code": "B1", "qty": "2"}, {"item_code": "B2", "qty": "1"}],
    }
    for denied in ("CC-FIN", "CC-OTHER", "CC-INACTIVE"):
        refused = client.post("/api/requisitions", headers=headers, json=payload | {"cost_centre": denied})
        assert refused.status_code == 422 and "your department" in refused.json()["detail"]
    made = client.post("/api/requisitions", headers=headers, json=payload)
    assert made.status_code == 200, made.text
    no = made.json()["id"]
    (mr,) = made.json()["material_request_nos"]
    assert (
        world.execute(text("select cost_centre_code from request_line where request_no = :n"), {"n": no}).scalar_one()
        == "CC-LOG"
    )
    assert (
        world.execute(text("select cost_centre_code from material_request where no = :n"), {"n": mr}).scalar_one()
        == "CC-LOG"
    )


def test_typed_request_activity_names_its_maker_and_uses_the_typed_reason(world: Session) -> None:
    world.execute(text("update item set stocked = false where code = 'B1'"))
    world.commit()
    headers = _headers(world.info["slug"], _asker(world), "Requester")
    made = client.post(
        "/api/requisitions",
        headers=headers,
        json={
            "need_by": (business_today() + timedelta(days=7)).isoformat(),
            "reason": "Repair the press",
            "lines": [{"item_code": "B1", "qty": "2"}, {"item_code": "B2", "qty": "4"}],
        },
    )
    assert made.status_code == 200, made.text
    no = made.json()["id"]
    detail = client.get(f"/api/requisitions/{no}", headers=headers)
    assert detail.json()["lines"][0]["reason"] == "Repair the press"
    (mr,) = made.json()["material_request_nos"]
    for kind, ref, label in (("request", no, "purchase"), ("material_request", mr, "material")):
        activity = client.get(f"/api/activity/{kind}/{ref}", headers=headers)
        assert activity.status_code == 200, activity.text
        event = next(event for event in activity.json()["events"] if event["action"] == f"Created the {label} request")
        assert event["who"] == "Keeper Mahesh" and event["mine"]
    worklist = client.get("/api/material-requests/mine?worklist=true", headers=headers)
    (need,) = worklist.json()["requests"]
    assert need["no"] == mr and D(need["amount"]) == D(4) * D(150)


def test_buying_excludes_drafts_and_requests_follow_both_order_lines_to_receipt(world: Session) -> None:
    world.execute(text("update item set stocked = false where code in ('B1', 'B2')"))
    world.commit()
    slug = world.info["slug"]
    requester = _headers(slug, _asker(world), "Requester")
    buyer = _headers(slug, _all(world)["buyer"], "Buyer")
    due = (business_today() + timedelta(days=7)).isoformat()
    made = client.post(
        "/api/requisitions",
        headers=requester,
        json={"need_by": due, "lines": [{"item_code": code, "qty": "2"} for code in ("B1", "B2")]},
    )
    assert made.status_code == 200, made.text
    no = made.json()["id"]
    url = "/api/requisitions"
    assert [row["id"] for row in client.get(url, headers=requester).json()] == [no]
    assert client.get(url, headers=buyer, params={"buying": True}).json() == []
    world.execute(text("update request set status = 'returned' where no = :n"), {"n": no})
    world.commit()
    assert client.get(url, headers=buyer, params={"buying": True}).json() == []

    world.execute(text("update request set status = 'approved' where no = :n"), {"n": no})
    world.execute(
        text("""
        insert into po (no, supplier_code, ship_to_location, request_no, status)
        values ('PO-FORM', 'S1', 'WH-BLR', :n, 'sent')
    """),
        {"n": no},
    )
    world.execute(
        text("""
        insert into po_line (po_no, line_no, request_no, request_line_no, qty, unit_price, gst_rate, taxable, source, need_by)
        values ('PO-FORM', 1, :n, 1, 2, 120, 0, 240, 'direct', cast(:due as date)),
               ('PO-FORM', 2, null, null, 4, 150, 0, 600, 'direct', cast(:due as date))
    """),
        {"n": no, "due": due},
    )
    world.execute(
        text("""
        insert into po_line_source (po_no, po_line_no, request_no, request_line_no, qty)
        values ('PO-FORM', 2, :n, 2, 2)
    """),
        {"n": no},
    )
    world.commit()
    assert world.execute(text("select status from request where no = :n"), {"n": no}).scalar_one() == "closed"
    (order,) = client.get(url, headers=buyer, params={"buying": True}).json()
    assert (order["id"], order["status"], order["order_due"]) == (no, "sent", due)

    world.execute(text("update po set status = 'part_received' where no = 'PO-FORM'"))
    world.execute(
        text("update po_line set status = 'part_received', received_qty = 2 where po_no = 'PO-FORM' and line_no = 2")
    )
    world.commit()
    assert client.get(f"{url}/{no}", headers=requester).json()["status"] == "sent"

    world.execute(
        text("update po_line set status = 'received', received_qty = qty where po_no = 'PO-FORM' and line_no = 1")
    )
    world.commit()
    (partial,) = client.get(url, headers=requester).json()
    assert partial["status"] == "part_received"
    detail = client.get(f"{url}/{no}", headers=requester).json()
    assert [line["order_status"] for line in detail["lines"]] == ["received", "sent"]

    world.execute(text("update po_line_source set status = 'received', received_qty = qty where po_no = 'PO-FORM'"))
    world.commit()
    assert client.get(f"{url}/{no}", headers=requester).json()["status"] == "received"
    world.execute(text("update po set status = 'closed' where no = 'PO-FORM'"))
    world.commit()
    assert client.get(f"{url}/{no}", headers=requester).json()["status"] == "closed"


def test_input_limits_warn_in_the_estimate_and_refuse_the_save(world: Session) -> None:
    world.execute(text("update item set stocked = false, standard_price = 100 where code = 'B1'"))
    world.execute(
        text(
            "insert into org_setting (key, value) values "
            "('max_input_quantity', '20'), ('max_input_line_value', '150'), ('max_need_by_days', '30') "
            "on conflict (key) do update set value = excluded.value"
        )
    )
    world.commit()
    headers = _headers(world.info["slug"], _asker(world), "Requester")
    today = business_today()
    estimate = client.get(
        "/api/requisition-form/estimate",
        params={"location": "WH-BLR", "lines": ["B1:2"]},
        headers=headers,
    )
    assert estimate.status_code == 200 and "at most" in estimate.json()["lines"][0]["warning"]
    for qty, date_, words in [
        ("2", today, "Estimated value"),
        ("21", today, "at most 20"),
        ("1", today + timedelta(days=31), "Needed by must be between"),
    ]:
        refused = client.post(
            "/api/requisitions",
            json={"lines": [{"item_code": "B1", "qty": qty}], "need_by": date_.isoformat()},
            headers=headers,
        )
        assert refused.status_code == 422 and words in refused.json()["detail"]
    assert world.execute(text("select count(*) from request")).scalar_one() == 0


def test_a_priority_chosen_on_the_form_is_kept_on_both_requests_and_an_emergency_needs_a_reason(world: Session) -> None:  # noqa: F811
    world.execute(text("update item set stocked = false where code = 'B1'"))
    world.commit()
    headers = _headers(world.info["slug"], _asker(world), "Requester")
    payload = {
        "need_by": (business_today() + timedelta(days=7)).isoformat(),
        "lines": [{"item_code": "B1", "qty": "2"}, {"item_code": "B2", "qty": "4"}],
    }

    no_reason = client.post("/api/requisitions", headers=headers, json=payload | {"priority": "emergency"})
    assert no_reason.status_code == 422 and "needs a reason" in no_reason.json()["detail"]
    unknown = client.post("/api/requisitions", headers=headers, json=payload | {"priority": "whenever"})
    assert unknown.status_code == 422 and "Priority must be" in unknown.json()["detail"]

    made = client.post(
        "/api/requisitions", headers=headers, json=payload | {"priority": "emergency", "reason": "Press down"}
    )
    assert made.status_code == 200, made.text
    (mr,) = made.json()["material_request_nos"]
    request_priority = world.execute(
        text("select priority from request where no = :n"), {"n": made.json()["id"]}
    ).scalar_one()
    assert request_priority == "emergency"
    assert (
        world.execute(text("select priority from material_request where no = :n"), {"n": mr}).scalar_one()
        == "emergency"
    )
