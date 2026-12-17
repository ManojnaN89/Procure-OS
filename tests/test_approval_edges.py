"""Edges of request approval: lines with no price, requests of several categories, people who left, logins that were
deactivated, one person on two steps, and the total after a lower quantity."""

from decimal import Decimal
from typing import Any

import pytest
from sqlalchemy import text
from sqlalchemy.orm import Session
from test_approval_email_reply import _reply
from test_approvals import PASSWORD, Logins, _audit, _request, _row, _submit, db, logins  # noqa: F401 - fixtures
from test_email_approvals import _gasket, outbox  # noqa: F401 - fixtures

from p2p.approvals import email_links, rules, workflow
from p2p.formulas.calendar import business_today
from p2p.formulas.money import round_money
from p2p.platform import setup_api, sod, tenants, users

D = Decimal


def _priced(db: Session, no: str, price: str, *, gl: str | None = "GL-CONS", category: str | None = None) -> None:
    db.execute(
        text("update request_line set est_price = :p, gl_code = :g, category_code = :c where request_no = :n"),
        {"p": price, "g": gl, "c": category, "n": no},
    )
    db.commit()


def _steps(db: Session, no: str) -> list[tuple[Any, ...]]:
    return [
        tuple(r)
        for r in db.execute(
            text("select step, approver, delegate, status from approval_step where request_no = :n order by step"),
            {"n": no},
        )
    ]


def _login_active(user_id: int, active: bool) -> None:
    with tenants.control_engine().begin() as c:
        c.execute(text("update app_user set active = :a where id = :i"), {"a": active, "i": user_id})


# ---- 1. a line with no estimate never lets a request approve itself --------------------------------------------


def test_a_request_with_an_unpriced_free_text_line_is_never_auto_approved(db: Session, logins: Logins) -> None:
    # given two requests inside the automatic band: one priced and with an account, one free-text line with no price
    priced = _request(db, "R-E1", "5000.00")
    _priced(db, priced, "5000.00")
    unpriced = _request(db, "R-E2", "5000.00")

    # when both are submitted
    auto = _submit(db, priced)
    held = _submit(db, unpriced)

    # then the priced one approves itself, the other goes to the first person above the automatic band, saying why
    assert auto.status == "approved"
    assert (held.status, held.approvers) == ("submitted", ["U3"])
    reason = db.execute(text("select route_reason from approval_step where request_no = :n"), {"n": unpriced}).scalar()
    assert "line 1 has no estimated price or account" in str(reason)


def test_a_priced_line_with_no_account_also_needs_a_person(db: Session, logins: Logins) -> None:
    # given a priced line that has no account, so the budget check leaves it out
    no = _request(db, "R-E3", "5000.00")
    _priced(db, no, "5000.00", gl=None)

    # when it is submitted, then a person decides it
    assert _submit(db, no).status == "submitted"


# ---- 2. a request of several categories meets every category's rules -------------------------------------------


def test_a_mixed_category_request_still_gets_the_category_rules_added_step(db: Session, logins: Logins) -> None:
    # given chemicals add the director to every request, and a request with a chemical line and a spares line
    db.execute(
        text(
            "insert into approval_rule (rule_code, document, min_value, max_value, category_code, department_code, "
            "spend_type, approver_chain, version, effective_from) values "
            "('REQ-CHM+', 'request', 0, 999999999, 'CHM', 'ANY', 'ANY', '+director', 1, '2024-11-01')"
        )
    )
    no = _request(db, "R-E4", "20000.00", requester="U4")
    db.execute(
        text(
            "insert into request_line (request_no, line_no, free_text, qty, status, est_price, gl_code, category_code) "
            "values (:n, 2, 'Bearing', 1, 'open', 10000, 'GL-CONS', 'MRO')"
        ),
        {"n": no},
    )
    db.execute(
        text("update request_line set est_price = 10000, gl_code = 'GL-CONS', category_code = 'CHM' where line_no = 1")
    )
    db.commit()

    # when it is submitted
    done = _submit(db, no)

    # then the chemical rule's added step is there after the manager's, as for a chemicals-only request
    assert done.approvers == ["U3", "U1"]
    both = rules.find_rule(db, "request", D("20000"), business_today(), spend_type="opex", categories=("MRO", "CHM"))
    assert both.roles == ("manager", "director")
    assert rules.find_rule(db, "request", D("20000"), business_today(), spend_type="opex", category="MRO").roles == (
        "manager",
    )


# ---- 3. people who left are skipped; nobody waits silently ------------------------------------------------------


def test_a_department_head_who_left_is_skipped_and_the_request_never_waits_silently(
    db: Session, logins: Logins
) -> None:
    # given the stores head has left (inactive), and the procurement head has no login
    db.execute(text("update org_user set active = false where code = 'U3'"))
    db.commit()
    stores = _request(db, "R-E5", "20000.00")  # nobody raised it: the stores department's head approves
    procurement = _request(db, "R-E6", "20000.00", dept="PUR")

    # when both are submitted
    moved = _submit(db, stores)
    stuck = _submit(db, procurement)

    # then the stores request goes to the head's own manager, who has a task
    assert moved.approvers == ["U2"]
    assert db.execute(
        text("select assignee from task where payload->>'request_no' = :n"), {"n": stores}
    ).scalar_one() == (logins.cfo)
    # and the procurement request says, on the request and in the audit, that nobody can decide it yet
    assert stuck.approvers == ["U5"]
    assert _row(db, procurement)["decision_reason"].startswith("Waiting: Procure Vikram has no working login")
    (held,) = _audit(db, "request.approver_no_login", procurement)
    assert held["after"] == {"approver": "U5"}


def test_a_request_whose_manager_is_inactive_routes_to_someone_active_or_is_refused_at_submit(
    db: Session, logins: Logins
) -> None:
    # given the storekeeper's manager (the stores head) has left
    db.execute(text("update org_user set active = false where code = 'U3'"))
    db.commit()
    no = _request(db, "R-E7", "20000.00", requester="U4")

    # when the storekeeper's request is submitted, then it goes to the next manager up who is still here
    assert _submit(db, no).approvers == ["U2"]

    # given everyone above the storekeeper has left
    db.execute(text("update org_user set active = false where code in ('U1', 'U2')"))
    db.commit()
    other = _request(db, "R-E8", "20000.00", requester="U4")

    # when it is submitted, then it is refused with the reason and stays a draft
    with pytest.raises(rules.ApprovalRuleError, match="cannot find who 'manager' is"):
        _submit(db, other)
    db.rollback()
    assert _row(db, other)["status"] == "draft"


def test_a_deputy_who_left_does_not_stand_in(db: Session, logins: Logins) -> None:
    # given the stores head is on leave with the procurement head as deputy, who has since left
    db.execute(text("insert into delegation (from_user, to_user, start_date) values ('U3', 'U5', '2026-01-01')"))
    db.execute(text("update org_user set active = false where code = 'U5'"))
    db.commit()

    # when the chain is worked out, then nobody stands in
    steps = rules.resolve_chain(db, ("dept_head",), requester=None, department="LOG", on_date=business_today())
    assert [(s.approver, s.delegate) for s in steps] == [("U3", None)]


# ---- 5. a deactivated login decides nothing -----------------------------------------------------------------------


def test_a_deactivated_approvers_email_link_and_reply_are_refused(
    db: Session,
    logins: Logins,
    outbox: list[dict[str, Any]],  # noqa: F811
) -> None:
    # given a request waiting for the stores head, who has the approval email and its link
    no = _gasket(db, "R-E9", "20000.00")
    token = email_links.make(db.info["slug"], no, 1, 1, logins.stores)

    # when the stores head's login is deactivated
    _login_active(logins.stores, False)

    # then the link, an email reply and the screen are all refused, and the request still waits
    with pytest.raises(email_links.LinkError, match="no longer waiting"):
        email_links.summary(db, email_links.read(token))
    with pytest.raises(email_links.LinkError):
        email_links.decide(db, email_links.read(token), "approve", None, "123456")
    assert _reply(db, no, "Approved") == "no_login"
    assert workflow.can_act(db, no, logins.stores) is False
    with pytest.raises(workflow.ApprovalError, match="deactivated"):
        workflow.approve(db, db.info["slug"], no, logins.stores)
    db.rollback()
    assert _row(db, no)["status"] == "submitted"


def test_a_deactivated_approver_cannot_decide_by_emailed_link(
    db: Session,
    logins: Logins,
    outbox: list[dict[str, Any]],  # noqa: F811
) -> None:
    # given a request waiting for the stores head, with the emailed link
    no = _gasket(db, "R-E10", "20000.00")
    token = email_links.make(db.info["slug"], no, 1, 1, logins.stores)
    admin = sod.user(logins.director)

    # when an administrator deactivates the stores head
    setup_api._person_active(db, admin, {"user_id": logins.stores, "active": False}, "left the company", True)  # noqa: SLF001

    # then the person record follows the login (audited), and the link no longer works
    assert db.execute(text("select active from org_user where code = 'U3'")).scalar_one() is False
    (change,) = _audit(db, "setup.person", str(logins.stores))
    assert change["after"] == {"active": False, "person": "U3"}
    with pytest.raises(email_links.LinkError):
        email_links.summary(db, email_links.read(token))

    # and reactivating the login brings the person back
    setup_api._person_active(db, admin, {"user_id": logins.stores, "active": True}, "came back", True)  # noqa: SLF001
    assert db.execute(text("select active from org_user where code = 'U3'")).scalar_one() is True
    assert users.is_active(logins.stores) is True


# ---- 7. one person never approves two steps of a round ------------------------------------------------------------


def test_the_deputy_who_is_also_the_next_approver_cannot_approve_both_steps(db: Session, logins: Logins) -> None:
    # given a two-step chain (stores head, then procurement head) and the stores head's deputy is the procurement head
    slug = db.info["slug"]
    procurement = users.create_user(slug, f"pur{db.info['sfx']}@x.example", PASSWORD, "Procure Vikram", "Approver")
    db.execute(
        text("insert into approval_rule (rule_code, document, min_value, max_value, category_code, department_code, "
             "spend_type, approver_chain, version, effective_from) values "
             "('REQ-PUR', 'request', 0, 999999999, 'ANY', 'PUR', 'ANY', 'manager>dept_head', 1, '2024-11-01')")
    )  # fmt: skip
    db.execute(text("insert into delegation (from_user, to_user, start_date) values ('U3', 'U5', '2026-01-01')"))
    db.commit()
    no = _request(db, "R-E11", "20000.00", dept="PUR", requester="U4")

    # when it is submitted, then the deputy stands in for nobody: they have their own step
    _submit(db, no)
    assert _steps(db, no) == [(1, "U3", None, "pending"), (2, "U5", None, "waiting")]
    assert workflow.can_act(db, no, procurement) is False

    # given the procurement head was made the first step's deputy anyway (an older delegation, an escalation)
    db.execute(text("update approval_step set delegate = 'U5' where request_no = :n and step = 1"), {"n": no})
    db.commit()

    # when they approve the first step, then they cannot approve the second one too
    assert workflow.approve(db, slug, no, procurement, "covering") == "submitted"
    with pytest.raises(workflow.ApprovalError, match="already approved a step"):
        workflow.approve(db, slug, no, procurement, "mine too")
    db.rollback()
    assert _row(db, no)["status"] == "submitted"


# ---- 8. the total after a lower quantity --------------------------------------------------------------------------


def test_lowering_a_quantity_keeps_the_total_equal_to_the_sum_of_rounded_lines(db: Session, logins: Logins) -> None:
    # given lines whose values end in half a paisa, and one line the approver will lower
    no = _request(db, "R-E12", "20002.02", requester="U4")
    db.execute(text("update request_line set qty = 2, uom = 'NOS', est_price = 10000 where request_no = :n"), {"n": no})
    for line_no in (2, 3):
        db.execute(
            text(
                "insert into request_line (request_no, line_no, free_text, qty, uom, status, est_price) "
                "values (:n, :l, 'Washer', 3, 'NOS', 'open', 0.335)"
            ),
            {"n": no, "l": line_no},
        )
    db.commit()
    _submit(db, no)

    # when the approver lowers the first line from 2 to 1
    workflow.approve(db, db.info["slug"], no, logins.stores, "one is enough", quantities={1: D("1")})

    # then the total is each line rounded to the paisa, added up (10,000 + 1.01 + 1.01), not the sum rounded once
    lines = db.execute(text("select qty, est_price from request_line where request_no = :n"), {"n": no}).all()
    assert _row(db, no)["total_value"] == sum((round_money(q * p) for q, p in lines), D(0)) == D("10002.02")
