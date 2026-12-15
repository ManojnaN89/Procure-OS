"""A deputy named for a date range also takes the requests already waiting with the approver (L2-12)."""

from datetime import timedelta

import pytest
from sqlalchemy import text
from sqlalchemy.orm import Session
from test_approvals import PASSWORD, TODAY, Logins, _audit, _request, _submit, db, logins  # noqa: F401 - fixtures
from test_email_approvals import _gasket, _step

from p2p.approvals import deputies, workflow
from p2p.formulas.calendar import BusinessCalendar, pin_today
from p2p.platform import decisions, users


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


def test_given_a_deputy_who_approved_the_first_step_when_they_also_stand_in_for_the_second_then_it_is_not_listed(
    db: Session,
    logins: Logins,  # noqa: F811
) -> None:
    # Given a two-step chain (stores head U3, then procurement head U5) and U2 deputises for both approvers
    slug = db.info["slug"]
    users.create_user(slug, f"pur{db.info['sfx']}@x.example", PASSWORD, "Procure Vikram", "Approver")
    db.execute(
        text("insert into approval_rule (rule_code, document, min_value, max_value, category_code, department_code, "
             "spend_type, approver_chain, version, effective_from) values "
             "('REQ-PUR', 'request', 0, 999999999, 'ANY', 'PUR', 'ANY', 'manager>dept_head', 1, '2024-11-01')")
    )  # fmt: skip
    db.execute(
        text(
            "insert into delegation (from_user, to_user, start_date) values ('U3', 'U2', '2026-01-01'), ('U5', 'U2', '2026-01-01')"
        )
    )
    db.commit()
    no = _request(db, "R-DW5", "20000.00", dept="PUR", requester="U4")
    _submit(db, no)
    assert no in _inbox(db, "U2")  # as the first approver's deputy it is theirs to decide

    # When U2 approves the first step
    assert workflow.approve(db, slug, no, logins.cfo, "standing in") == "submitted"

    # Then the second step, which they cannot approve (one person never approves two steps), is not in their list
    with pytest.raises(workflow.ApprovalError, match="already approved a step"):
        workflow.approve(db, slug, no, logins.cfo, "and this one")
    db.rollback()
    assert no not in _inbox(db, "U2")
    assert no in _inbox(db, "U5")  # the approver of the second step still has it
