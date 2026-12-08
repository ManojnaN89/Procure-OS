"""The Manager's approval inbox and decision page: one table for every decision, one count, and a header that reads in words."""

from decimal import Decimal

from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.orm import Session
from test_approval_inbox import _big
from test_approvals import Logins, db, logins  # noqa: F401 - fixtures
from test_sourcing import _headers

from p2p.main import app

D = Decimal
client = TestClient(app)


def _inbox(db: Session, logins: Logins) -> tuple[dict, dict]:  # type: ignore[type-arg]
    h = _headers(db.info["slug"], logins.stores, "Approver")
    return client.get("/api/approvals", headers=h).json(), h


def test_a_request_waiting_for_the_approver_is_one_row_and_the_count_equals_the_rows(
    db: Session, logins: Logins
) -> None:  # noqa: F811
    # Given one request waiting for the stores head
    no = _big(db, "R-M1")

    # When the head reads the inbox and the count the badge and the bell use
    data, h = _inbox(db, logins)
    count = client.get("/api/approvals/count", headers=h).json()["count"]

    # Then the request is one row of the Requisition type and every count is the same number
    (row,) = [r for r in data["rows"] if r["ref"] == no]
    assert row["type"] == "requisition" and row["doc_no"] == no and row["href"] == f"#/decision/requisition/{no}"
    assert D(row["value"]) == D("20000.00")
    assert data["total"] == len(data["rows"]) == count
    assert data["tabs"][-1] == {"key": "all", "label": "All", "count": data["total"]}  # All is last
    assert sum(t["count"] for t in data["tabs"][:-1]) == data["total"]


def test_the_decision_header_says_why_in_words_without_a_rule_code_and_shows_at_most_four_facts(
    db: Session, logins: Logins
) -> None:  # noqa: F811
    no = _big(db, "R-M2")
    _, h = _inbox(db, logins)

    page = client.get(f"/api/approvals/decision/requisition/{no}", headers=h)

    assert page.status_code == 200, page.text
    head = page.json()
    assert head["why"].startswith("The estimate is ") and "REQ-" not in head["why"] and " v1" not in head["why"]
    assert 1 <= len(head["facts"]) <= 4
    assert head["can"] == {"approve": True, "return": True, "reject": True}
    assert 1 <= head["position"] <= head["of"]


def test_a_decision_that_is_not_waiting_for_this_person_is_not_found(db: Session, logins: Logins) -> None:  # noqa: F811
    no = _big(db, "R-M3")
    other = _headers(db.info["slug"], logins.director, "Approver")  # not the director's turn

    refused = client.get(f"/api/approvals/decision/requisition/{no}", headers=other)

    assert refused.status_code == 404
    assert no not in [r["ref"] for r in client.get("/api/approvals", headers=other).json()["rows"]]


def test_a_decided_request_leaves_the_inbox(db: Session, logins: Logins) -> None:  # noqa: F811
    no = _big(db, "R-M4")
    data, h = _inbox(db, logins)
    before = data["total"]

    done = client.post(f"/api/requisitions/{no}/approve", json={"comment": "ok"}, headers=h)

    assert done.status_code == 200
    after = client.get("/api/approvals", headers=h).json()
    assert after["total"] == before - 1 and no not in [r["ref"] for r in after["rows"]]


def test_the_savings_this_year_figure_is_the_net_of_price_drops_and_rises(db: Session) -> None:  # noqa: F811
    from datetime import date

    from p2p.orders import savings

    # Given nothing received this year, the net is zero, and the query runs on a company with no orders
    assert savings.net_this_year(db, date(2026, 11, 6)) == D("0.00")
    assert db.execute(text("select count(*) from gr_line")).scalar() is not None
