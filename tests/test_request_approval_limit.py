"""Who approves a purchase request (owner's rule, 9 Dec 2026): what the system makes needs no approval (see
test_system_requests.py); what a person makes is approved automatically up to the limit in the approval rule rows
(Rs 50,000 in the Apex profile) and goes to the rule's approvers above it. The limit is data: the versioned
`approval_rule` rows, read by the submit and by the Autopilot's approval check alike, so the two never disagree.
Budget, an unpriced line and segregation of duties apply to a person's request as before."""

from datetime import date
from decimal import Decimal

import pytest
from sqlalchemy import text
from sqlalchemy.orm import Session
from test_approval_edges import _priced
from test_approvals import TODAY, Logins, _audit, _request, _row, db, logins  # noqa: F401 - fixtures
from test_autopilot_policy import NOW, activate, company, made_company, settings_hook  # noqa: F401 - fixtures
from test_budget import _ask, _budgets
from test_system_requests import _steps

from p2p.approvals import rules, workflow
from p2p.platform import sod

D = Decimal
LIMIT_FROM = date(2026, 12, 1)  # the day the 50,000 rows start; the fixture's earlier band is 15,000
BEFORE = date(2026, 11, 30)


def _fifty_thousand(db: Session) -> None:
    """A new version of the two request rows from 1 Dec: automatic up to 50,000, the manager above it."""
    db.execute(
        text(
            "update approval_rule set effective_to = '2026-11-30' "
            "where rule_code in ('REQ-01', 'REQ-02') and version = 2"
        )
    )
    for code, low, high, chain in (
        ("REQ-01", "0.00", "50000.00", "auto"),
        ("REQ-02", "50000.01", "100000.00", "manager"),
    ):
        db.execute(
            text(
                "insert into approval_rule (rule_code, document, min_value, max_value, category_code, department_code, "
                "spend_type, approver_chain, version, effective_from) values "
                "(:c, 'request', :lo, :hi, 'ANY', 'ANY', 'opex', :ch, 3, '2026-12-01')"
            ),
            {"c": code, "lo": low, "hi": high, "ch": chain},
        )
    db.commit()


def _person_request(db: Session, no: str, value: str, requester: str = "U4") -> str:
    """A priced request a person typed in on a form."""
    _request(db, no, value, requester=requester)
    _priced(db, no, value)
    return no


def _submit_on(db: Session, no: str, day: date) -> workflow.Submitted:
    return workflow.submit(db, db.info["slug"], no, sod.user(1), today=day)


@pytest.mark.parametrize(
    ("value", "status", "approvers"),
    [("50000.00", "approved", []), ("50000.01", "submitted", ["U3"]), ("100000.00", "submitted", ["U3"])],
)
def test_a_persons_request_up_to_50000_approves_itself_and_one_paisa_more_goes_to_the_manager(
    db: Session,  # noqa: F811
    logins: Logins,  # noqa: F811
    value: str,
    status: str,
    approvers: list[str],
) -> None:
    # given the 50,000 rows in force and a request a person typed in
    _fifty_thousand(db)
    no = _person_request(db, "R-L1", value)

    # when it is submitted
    result = _submit_on(db, no, LIMIT_FROM)

    # then it approves itself at the limit and goes to the manager one paisa above it
    assert (result.status, result.approvers) == (status, approvers)
    if status == "approved":
        assert result.rule_code == "REQ-01" and result.rule_version == 3
        assert "Auto-approved under rule REQ-01 v3" in _row(db, no)["decision_reason"]
        assert len(_audit(db, "request.auto_approve", no)) == 1 and _steps(db, no) == 0


def test_the_limit_is_read_from_the_versioned_row_so_the_old_one_holds_until_the_new_one_starts(
    db: Session,  # noqa: F811
    logins: Logins,  # noqa: F811
) -> None:
    # given two requests of 30,000 and rows that raise the automatic limit from 15,000 to 50,000 on 1 Dec
    _fifty_thousand(db)
    early = _person_request(db, "R-V1", "30000.00")
    later = _person_request(db, "R-V2", "30000.00")

    # when one is submitted the day before and the other on the day
    before, after = _submit_on(db, early, BEFORE), _submit_on(db, later, LIMIT_FROM)

    # then the old band decided the first (the manager) and the new one the second (nobody)
    assert (before.status, before.rule_version, before.approvers) == ("submitted", 2, ["U3"])
    assert (after.status, after.rule_version, after.approvers) == ("approved", 3, [])
    # and moving the limit again moves the outcome: raised to 80,000 from the new rows' day, a 60,000 request approves
    db.execute(text("update approval_rule set max_value = 80000 where rule_code = 'REQ-01' and version = 3"))
    db.execute(text("update approval_rule set min_value = 80000.01 where rule_code = 'REQ-02' and version = 3"))
    db.commit()
    assert _submit_on(db, _person_request(db, "R-V3", "60000.00"), LIMIT_FROM).status == "approved"


def test_a_persons_request_within_the_limit_but_over_budget_still_goes_to_the_budget_owner(
    db: Session,  # noqa: F811
    logins: Logins,  # noqa: F811
) -> None:
    # given the 50,000 rows, CC1 (owned by the procurement head, U5) with 5,000 left and the company asking for budget
    _fifty_thousand(db)
    _budgets(db)  # warn policy: the request is not refused, it needs the owner
    db.execute(text("update cost_centre set department_code = 'LOG', owner_user = 'U5' where code = 'CC1'"))
    db.commit()
    _ask(db, "R-A", "895000", cc="CC1", status="approved")  # April to December is 900,000
    no = _ask(db, "R-B", "30000", cc="CC1")
    db.execute(text("update request set requester = 'U4' where no = :n"), {"n": no})
    db.commit()

    # when it is submitted
    result = _submit_on(db, no, date(2026, 12, 1))

    # then it does not approve itself though 30,000 is within the limit: the manager decides, then the budget owner
    assert result.status == "submitted" and result.approvers == ["U3", "U5"]
    assert [
        r[0] for r in db.execute(text("select role from approval_step where request_no = :n order by step"), {"n": no})
    ] == [
        "manager",
        "budget_owner",
    ]


def test_a_persons_request_over_a_blocking_budget_cannot_be_submitted_at_all(
    db: Session,  # noqa: F811
    logins: Logins,  # noqa: F811
) -> None:
    # given the same over-budget request while the company's budget policy blocks
    _fifty_thousand(db)
    _budgets(db, "block")
    _ask(db, "R-A", "895000", cc="CC1", status="approved")
    no = _ask(db, "R-B", "30000", cc="CC1")

    # when it is submitted, then the budget policy refuses it before any limit is looked at
    with pytest.raises(workflow.ApprovalError, match="budget policy blocks it"):
        _submit_on(db, no, LIMIT_FROM)
    assert _row(db, no)["status"] == "draft"


def test_a_persons_unpriced_request_within_the_limit_never_approves_itself(
    db: Session,  # noqa: F811
    logins: Logins,  # noqa: F811
) -> None:
    # given the 50,000 rows and a typed request of 30,000 whose line has no estimate and no account
    _fifty_thousand(db)
    no = _request(db, "R-U1", "30000.00", requester="U4")

    # when it is submitted
    result = _submit_on(db, no, LIMIT_FROM)

    # then its value and budget cannot be known, so the manager decides it
    assert (result.status, result.approvers) == ("submitted", ["U3"])
    why = db.execute(text("select route_reason from approval_step where request_no = :n"), {"n": no}).scalar_one()
    assert "no estimated price or account" in why


def test_segregation_of_duties_holds_above_the_limit_the_requester_never_approves_their_own(
    db: Session,  # noqa: F811
    logins: Logins,  # noqa: F811
) -> None:
    # given a 60,000 request the stores head (the manager the rules name) made himself
    _fifty_thousand(db)
    no = _person_request(db, "R-D1", "60000.00", requester="U3")
    result = _submit_on(db, no, LIMIT_FROM)
    assert result.status == "submitted" and "U3" not in result.approvers  # the rules do not hand it back to him

    # when he tries to approve it, then he cannot
    with pytest.raises(workflow.ApprovalError, match="segregation of duties|not your turn"):
        workflow.approve(db, db.info["slug"], no, logins.stores)
    assert _row(db, no)["status"] == "submitted"


def test_the_limit_without_a_band_that_approves_itself_is_zero(db: Session) -> None:  # noqa: F811
    # given the fixture's rows and a company that removes its automatic band
    db.execute(text("delete from approval_rule where rule_code like 'REQ-0%' and approver_chain = 'auto'"))
    db.commit()

    # when the limit is asked for a 30,000 request, then there is none
    assert rules.automatic_limit(db, "request", D("30000"), TODAY, spend_type="opex") == D(0)


# ---- the same limit through the Autopilot's approval check ------------------------------------------------------


def _typed_demand(company, no: str, value: str) -> str:  # noqa: ANN001 - the fixture from test_autopilot_policy
    """A typed request of this value, linked to a person's demand line the way the intake does."""
    db = company.db
    _budgets(db)
    _ask(db, no, value, cc="CC1")
    db.execute(text("update request set requester = 'U4' where no = :n"), {"n": no})
    demand = db.execute(
        text(
            "insert into autopilot_demand_line (source_kind, source_system, source_ref, source_line, qty, need_by, "
            "location_code, case_key, requester) values ('manual', 'platform', :n, '1', 5, :d, 'WH-BLR', :n, 'U4') "
            "returning id"
        ),
        {"n": no, "d": TODAY},
    ).scalar_one()
    db.execute(
        text(
            "insert into autopilot_demand_link (demand_id, document_type, document_ref, document_line, role, qty, "
            "source_revision) values (:i, 'request', :n, '1', 'request', 5, 1)"
        ),
        {"i": demand, "n": no},
    )
    db.commit()
    return no


@pytest.mark.parametrize(("value", "status"), [("50000.00", "approved"), ("50000.01", "submitted")])
def test_a_typed_request_goes_through_the_autopilot_by_the_same_rule_row_as_through_the_form(
    company,  # noqa: ANN001, F811
    value: str,
    status: str,
) -> None:
    # given the Autopilot policy (its own limit 50,000 is for orders) and the 50,000 request rows from today
    activate(company)
    db = company.db
    db.execute(
        text(
            "update approval_rule set effective_to = '2026-11-05' where rule_code in ('REQ-01','REQ-02') and version = 2"
        )
    )
    for code, low, high, chain in (
        ("REQ-01", "0.00", "50000.00", "auto"),
        ("REQ-02", "50000.01", "100000.00", "manager"),
    ):
        db.execute(
            text(
                "insert into approval_rule (rule_code, document, min_value, max_value, category_code, department_code, "
                "spend_type, approver_chain, version, effective_from) values "
                "(:c, 'request', :lo, :hi, 'ANY', 'ANY', 'opex', :ch, 3, '2026-11-06')"
            ),
            {"c": code, "lo": low, "hi": high, "ch": chain},
        )
    db.commit()
    no = _typed_demand(company, "R-AP1", value)

    # when it goes through the Autopilot
    stopped = workflow.submit_autopilot(
        db, company.slug, no, now=NOW, attempt_key="t",
        source_facts={"source_kind": "manual", "duplicates": [], "requires_erp": False},
    )  # fmt: skip

    # then 50,000.00 is approved under the policy and 50,000.01 went to the manager, by the one rule row
    assert stopped is None and _row(db, no)["status"] == status
    stops = db.execute(
        text("select reason_code, checks from autopilot_log where action = 'request.approve' and subject_ref = :n"),
        {"n": no},
    ).one()
    if status == "approved":
        assert stops.reason_code == "allowed" and _row(db, no)["decision_reason"].startswith("Autopilot policy v")
    else:
        assert stops.reason_code == "over_limit_request" and _steps(db, no) == 1
        limit = next(c for c in stops.checks if c["code"] == "over_limit_request")["evidence"]["limit"]
        assert D(str(limit)) == D("50000")  # the limit it says is the rule's, not the policy's
