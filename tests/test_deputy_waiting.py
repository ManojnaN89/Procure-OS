"""A deputy named for a date range also takes the requests already waiting with the approver (L2-12)."""

from datetime import timedelta

import pytest
from sqlalchemy import text
from sqlalchemy.orm import Session
from test_approvals import TODAY, Logins, _audit, db, logins  # noqa: F401 - fixtures
from test_email_approvals import _gasket, _step

from p2p.approvals import deputies, workflow
from p2p.formulas.calendar import BusinessCalendar, pin_today
from p2p.platform import decisions


@pytest.fixture(autouse=True)
def _pinned() -> None:
    pin_today(TODAY)
    yield  # type: ignore[misc]
    pin_today(None)


def _inbox(db: Session, person: str) -> list[str]:
    return [row["record"] for row in decisions._request_approvals(db, person, TODAY, BusinessCalendar())]


def test_given_a_request_already_waiting_when_a_deputy_is_named_from_today_then_the_deputy_sees_and_approves_it(
    db: Session,
    logins: Logins,  # noqa: F811
) -> None:
    slug = db.info["slug"]
    no = _gasket(db, "R-DW1", "20000.00")
    assert _step(db, no)["approver"] == "U3" and _step(db, no)["delegate"] is None

    deputies.name_deputy(db, slug, logins.stores, "U2", TODAY, TODAY + timedelta(days=5), "Leave")

    assert _step(db, no)["delegate"] == "U2" and no in _inbox(db, "U2")
    assert workflow.approve(db, slug, no, logins.cfo, "standing in") == "approved"
    (row,) = _audit(db, "request.approve", no)
    assert row["after"]["on_behalf_of"] == "U3"


def test_given_a_range_that_starts_later_when_the_day_comes_then_the_deputy_sees_and_approves_the_waiting_request(
    db: Session,
    logins: Logins,  # noqa: F811
) -> None:
    slug = db.info["slug"]
    no = _gasket(db, "R-DW2", "20000.00")
    deputies.name_deputy(db, slug, logins.stores, "U2", TODAY + timedelta(days=2), TODAY + timedelta(days=4))
    assert _step(db, no)["delegate"] is None and no not in _inbox(db, "U2")  # not started: the approver's alone

    with pytest.raises(workflow.ApprovalError, match="not your turn"):
        workflow.approve(db, slug, no, logins.cfo)
    pin_today(TODAY + timedelta(days=2))
    started = TODAY + timedelta(days=2)
    assert no in [row["record"] for row in decisions._request_approvals(db, "U2", started, BusinessCalendar())]
    assert workflow.approve(db, slug, no, logins.cfo, "back from leave") == "approved"

    assert _step_delegate(db, no) == "U2"
    assert [r["after"]["deputy"] for r in _audit(db, "request.deputy", no)] == ["U2"]


def test_given_the_range_is_over_when_the_deputy_tries_a_waiting_request_then_it_is_refused_and_not_listed(
    db: Session,
    logins: Logins,  # noqa: F811
) -> None:
    slug = db.info["slug"]
    no = _gasket(db, "R-DW3", "20000.00")
    deputies.name_deputy(db, slug, logins.stores, "U2", TODAY + timedelta(days=2), TODAY + timedelta(days=3))
    over = TODAY + timedelta(days=4)
    pin_today(over)

    assert no not in [row["record"] for row in decisions._request_approvals(db, "U2", over, BusinessCalendar())]
    with pytest.raises(workflow.ApprovalError, match="not your turn"):
        workflow.approve(db, slug, no, logins.cfo)


def test_given_the_deputy_asked_for_the_request_when_a_deputy_is_named_then_they_cannot_decide_it(
    db: Session,
    logins: Logins,  # noqa: F811
) -> None:
    slug = db.info["slug"]
    no = _gasket(db, "R-DW4", "20000.00", requester="U2")

    deputies.name_deputy(db, slug, logins.stores, "U2", TODAY, TODAY + timedelta(days=5))

    assert _step(db, no)["delegate"] is None and no not in _inbox(db, "U2")
    with pytest.raises(workflow.ApprovalError, match="not your turn"):
        workflow.approve(db, slug, no, logins.cfo)


def _step_delegate(db: Session, no: str) -> str | None:
    return db.execute(
        text("select delegate from approval_step where request_no = :n order by step limit 1"), {"n": no}
    ).scalar()
