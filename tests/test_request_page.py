"""The purchase request page reads, for each line, how it is bought (the stored sourcing decision, else the route the
versioned rule gives it today), the likely suppliers and the last price paid; for the request, how it was raised, its
budget before and after, the records it led to, a summary and checks from the figures, and one history.
Same small company as test_sourcing."""

from decimal import Decimal
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.orm import Session
from test_sourcing import PASSWORD, _headers, _price, _request, db  # noqa: F401 - db is the fixture

from p2p.main import app
from p2p.platform import users

D = Decimal
client = TestClient(app)


def _buyer(db: Session) -> dict[str, str]:
    slug, sfx = db.info["slug"], db.info["sfx"]
    return _headers(slug, users.create_user(slug, f"b{sfx}@x.example", PASSWORD, "Buyer", "Buyer"), "Buyer")


def _page(db: Session, no: str, headers: dict[str, str]) -> dict[str, Any]:
    response = client.get(f"/api/requisitions/{no}", headers=headers)
    assert response.status_code == 200, response.text
    detail: dict[str, Any] = response.json()
    assert detail["lines"] and detail["approval"]  # every existing field is still there
    return detail["page"]  # type: ignore[no-any-return]


def _priced(db: Session, no: str, price: str) -> None:
    db.execute(text("update request_line set est_price = :p where request_no = :n"), {"p": D(price), "n": no})
    db.commit()


@pytest.mark.parametrize(
    ("price", "quotes", "reason"),
    [
        ("999.99", 1, "under Rs 25,000;"),  # Rs 24,999.75
        ("1000", 2, "Rs 25,000 to Rs 2 lakh needs 2 competing quotes"),  # exactly Rs 25,000
        ("8000", 2, "Rs 25,000 to Rs 2 lakh needs 2 competing quotes"),  # exactly Rs 2,00,000
        ("8000.01", 3, "value above Rs 2 lakh needs 3 competing quotes"),  # Rs 2,00,000.25
    ],
)
def test_a_never_bought_line_has_no_last_price_and_its_route_comes_from_the_rule_bands(
    db: Session, price: str, quotes: int, reason: str
) -> None:
    # given a request of 25 seals, never bought, nothing decided yet
    no = _request(db, "R-BAND", [("B", "25", None, "C1")], status="submitted")
    _priced(db, no, price)

    # when the page reads it
    page = _page(db, no, _buyer(db))

    # then the line has no last price, and the route asks for the quotes the rule's band gives its value
    line = page["lines"]["1"]
    assert line["last_paid"] is None
    assert D(line["estimate_value"]) == D(price) * 25
    route = line["route"]
    assert (route["kind"], route["quotes"], route["decided"]) == ("rfq", quotes, False)
    assert reason in route["reason"]
    assert page["buying"]["rfq"]["lines"] == 1


def test_the_budget_before_this_request_and_after_add_up_to_the_budget(db: Session) -> None:
    # given a budget of Rs 1,00,000 a month for materials at the store, and a draft request charged to it
    db.execute(text("insert into gl_account (code, name) values ('G1', 'Materials')"))
    db.execute(
        text("insert into cost_centre (code, name, location_code, active) values ('CC1', 'Production', 'WH-BLR', true)")
    )
    for month in range(12):
        year, mon = (2026, 4 + month) if month < 9 else (2027, month - 8)
        db.execute(
            text(
                "insert into budget (cost_centre_code, gl_code, period, amount, version, policy) "
                "values ('CC1', 'G1', :p, 100000, 1, 'warn')"
            ),
            {"p": f"{year}-{mon:02d}"},
        )
    no = _request(db, "R-BUDGET", [("B", "10", None, "C1")], status="draft")
    db.execute(
        text(
            "update request_line set gl_code = 'G1', cost_centre_code = 'CC1', est_price = 1500 where request_no = :n"
        ),
        {"n": no},
    )
    db.commit()

    # when the page reads it
    page = _page(db, no, _buyer(db))

    # then the account shows what was used before, this request and what is left, which add up to the budget
    (shown,) = page["budget"]
    assert shown["account"] == "G1 Materials"
    assert D(shown["this"]) == D(15000)
    assert D(shown["before"]) + D(shown["this"]) + D(shown["after"]) == D(shown["budget"])
    assert shown["policy"] == "warn"
    assert page["summary"]["checks"][0]["title"] == "Budget has room"


def test_a_decided_request_keeps_its_trail_and_shows_the_route_sourcing_chose(db: Session) -> None:
    # given an approved request: bearings under contract, seals that need quotes
    headers = _buyer(db)
    _price(db, "S1", "A", "100")
    no = _request(db, "R-DONE", [("A", "1", None, "C1"), ("B", "5", None, "C1")])
    assert client.post(f"/api/requisitions/{no}/source", headers=headers).status_code == 200

    # when the page reads it after sourcing
    page = _page(db, no, headers)

    # then each line shows the stored decision, and the trail and history name the RFQ it led to
    bearing, seal = page["lines"]["1"]["route"], page["lines"]["2"]["route"]
    assert (bearing["kind"], bearing["decided"], bearing["contract"]) == ("contract", True, "K-ACTIVE")
    assert (seal["kind"], seal["decided"], seal["rfq_no"]) == ("rfq", True, "RFQ-2627-00001")
    assert seal["reason"]  # the decision's own reason
    assert [r["no"] for r in page["trail"]["rfqs"]] == ["RFQ-2627-00001"]
    assert any(event["title"] == "RFQ-2627-00001 made" for event in page["history"])
    assert page["waiting"] is None
    assert page["origin"]["kind"] == "person"


def test_a_stored_reason_is_shown_without_the_list_of_failed_route_tests() -> None:
    from p2p.requests.request_page import short_reason  # noqa: PLC0415

    stored = "quotation: Rs 82,800 in 30 days needs 2 quotes (failed: no contract; never bought (within 90)); asked 3"
    assert short_reason(stored) == "Rs 82,800 in 30 days needs 2 quotes; asked 3"
    assert short_reason("Contract K-1 with Alpha: Rs 100 per NOS") == "Contract K-1 with Alpha: Rs 100 per NOS"
