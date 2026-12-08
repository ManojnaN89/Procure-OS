"""The company's budget rule (owner decision 8 Dec 2026): one warning share (`budget_warn_pct`, 90) used everywhere, stock
from the plan (the ERP's MRP and purchase requisitions, a reorder point) is not budgeted, an over-budget request needs
its budget owner with a written reason, and an order is checked again only when its price raises the commitment.
CC1 has 800,000 from April to November in the shared fixture (`test_budget._budgets`)."""

from datetime import date
from decimal import Decimal

import pytest
from sqlalchemy import text
from sqlalchemy.orm import Session
from test_approvals import PASSWORD, TODAY, Logins, _row, _submit, db, logins  # noqa: F401 - fixtures
from test_budget import _ask, _budgets, _check
from test_system_requests import _material_need

from p2p.approvals import budget, budget_overview, workflow
from p2p.formulas import boards
from p2p.formulas.budget import UNBUDGETED_SOURCES, budget_applies, budget_status, recheck_needed
from p2p.platform import sod, users

D = Decimal


# ---- the arithmetic ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("used", "attention", "tone"),
    [
        ("89.99", False, ""),
        ("90.00", True, "amber"),  # exactly the warning share
        ("100.00", True, "amber"),  # exactly 100% is still within the budget on the Dashboard
        ("100.01", True, "red"),
    ],
)
def test_the_dashboard_counts_and_colours_a_budget_from_the_warning_share(
    used: str, attention: bool, tone: str
) -> None:
    assert boards.budget_needs_attention(D(used), D(100), D(90)) is attention
    assert boards.budget_tone(D(used), D(100), D(90)) == tone


def test_the_dashboard_follows_a_company_that_changed_the_warning_share() -> None:
    assert boards.budget_needs_attention(D("84.99"), D(100), D(85)) is False
    assert boards.budget_needs_attention(D("85"), D(100), D(85)) is True


@pytest.mark.parametrize(
    ("used", "status"),
    [("89.99", "ok"), ("90.00", "near"), ("99.99", "near"), ("100.00", "over"), ("100.01", "over")],
)
def test_the_budgets_page_is_near_from_90_and_over_at_100(used: str, status: str) -> None:
    assert budget_status(D(used), D(100)) == status


def test_a_request_is_over_only_above_100_while_the_budgets_page_says_over_at_exactly_100() -> None:
    # the request check allows exactly what is left (its own rule); the page marks a fully used budget as over
    assert budget.check_budget(D(100), D(0), D(100)).status == "warn"
    assert budget_status(D(100), D(100)) == "over"


@pytest.mark.parametrize(
    ("sources", "applies"),
    [
        (set(), True),  # a request a person made
        ({"mrp"}, False),
        ({"erp_mrp"}, False),
        ({"erp_pr"}, False),
        ({"replenishment"}, False),
        ({"mrp", "erp_pr", "replenishment"}, False),
        ({"production_order"}, True),  # a production order's shortfall is budgeted
        ({"joiner"}, True),
        ({"mrp", "production_order"}, True),  # one other source keeps it checked
    ],
)
def test_only_a_request_made_wholly_of_stock_sources_skips_the_budget(sources: set[str], applies: bool) -> None:
    assert budget_applies(sources) is applies
    assert UNBUDGETED_SOURCES == {"mrp", "erp_mrp", "erp_pr", "replenishment"}


def test_an_order_is_checked_again_only_when_it_costs_more_than_the_request_held() -> None:
    assert recheck_needed(D("1000.01"), D("1000")) is True
    assert recheck_needed(D("1000"), D("1000")) is False
    assert recheck_needed(D("900"), D("1000")) is False


# ---- one threshold for the company --------------------------------------------------------------


def test_every_screen_reads_the_one_warning_share_from_the_setting(db: Session) -> None:  # noqa: F811
    # given no setting, the default is 90 for the check, the page and the alerts alike
    assert budget.warn_pct(db) == D(90)
    assert budget_overview.overview(db, date(2026, 12, 8))["near_pct"] == "90"

    # when the company sets 95, then they all follow
    db.execute(text("insert into org_setting (key, value) values ('budget_warn_pct', '95')"))
    db.commit()
    assert budget.warn_pct(db) == D(95)
    assert budget_overview.overview(db, date(2026, 12, 8))["near_pct"] == "95"


# ---- stock from the plan is not budgeted --------------------------------------------------------


def _stock(db: Session, no: str, value: str, kind: str, *, requester: str | None = None, cc: str = "CC1") -> str:
    """A request for stock as the platform writes it (channel planning), buying for a material request of this kind."""
    _ask(db, no, value, cc=cc)
    db.execute(
        text("update request set channel = 'planning', requester = :r, source_ref = 'MR-x' where no = :n"),
        {"n": no, "r": requester},
    )
    db.commit()
    _material_need(db, no, kind, key=no)
    return no


@pytest.mark.parametrize("kind", ["mrp", "erp_pr"])
def test_a_request_for_stock_from_the_erp_is_not_checked_and_holds_no_budget(db: Session, kind: str) -> None:  # noqa: F811
    # given CC1 with 5,000 left and an ERP request of 20,000 on it
    _budgets(db)
    _ask(db, "R-A", "795000", cc="CC1", status="approved")
    no = _stock(db, "R-S1", "20000", kind)

    # when it is checked and submitted
    assert budget.unbudgeted(db, no) and _check(db, no) == []
    _submit(db, no)

    # then it is flagged, its note says it is not budgeted, and the next request sees only R-A held in CC1
    assert _row(db, no)["budget_exempt"] is True
    assert budget.NOT_BUDGETED in budget.request_note(db, no, [])
    (other,) = _check(db, _ask(db, "R-2", "1000", cc="CC1"))
    assert other.check.committed == D("795000") and other.check.status == "warn"
    row = next(r for r in budget_overview.overview(db, date(2026, 11, 20))["rows"] if r["holder"] == "CC1")
    assert row["committed"] == "795000.00" and row["pending"] == "0.00"


def test_a_reorder_point_request_is_not_budgeted_even_when_a_person_restocks(db: Session) -> None:  # noqa: F811
    _budgets(db)
    for no, person in (("R-S2", None), ("R-S3", "U4")):
        _ask(db, no, "20000", cc="CC1")
        db.execute(
            text(
                "update request set channel = 'planning', requester = :r, source_ref = 'replenishment:2026-11-01:x' where no = :n"
            ),
            {"n": no, "r": person},
        )
    db.commit()

    assert budget.unbudgeted(db, "R-S2") and budget.unbudgeted(db, "R-S3")
    assert _check(db, "R-S2") == [] and _check(db, "R-S3") == []


def test_a_production_order_shortfall_and_a_persons_request_are_still_budgeted(db: Session) -> None:  # noqa: F811
    _budgets(db)
    shortfall = _stock(db, "R-S4", "20000", "production_order")
    mixed = _stock(db, "R-S5", "20000", "mrp")
    _material_need(db, mixed, "production_order", key="R-S5b")  # a second, budgeted source on the same request
    typed = _ask(db, "R-S6", "20000", cc="CC1")

    for no in (shortfall, mixed, typed):
        assert not budget.unbudgeted(db, no)
        (check,) = _check(db, no)
        assert check.check.requested == D("20000")


# ---- over 100%: the budget owner decides, with a reason -----------------------------------------


def _owner_login(db: Session, code: str, sfx: str, name: str) -> int:
    return users.create_user(db.info["slug"], f"{code}{sfx}@x.example", PASSWORD, name, "Approver")


def _over_budget(db: Session, requester: str | None, owner: str | None) -> str:
    """CC1 (production, in the stores department) with 5,000 left; a 12,000 request on it needs the manager anyway."""
    _budgets(db)
    db.execute(text("update cost_centre set department_code = 'LOG', owner_user = :o where code = 'CC1'"), {"o": owner})
    db.commit()
    _ask(db, "R-A", "795000", cc="CC1", status="approved")
    no = _ask(db, "R-1", "12000", cc="CC1")
    db.execute(text("update request set requester = :r where no = :n"), {"r": requester, "n": no})
    db.commit()
    return no


def _steps(db: Session, no: str) -> list[tuple[str, str]]:
    return [
        (r[0], r[1])
        for r in db.execute(
            text("select approver, role from approval_step where request_no = :n order by step"), {"n": no}
        )
    ]


def test_an_over_budget_request_needs_the_cost_centre_owner_with_a_reason(db: Session, logins: Logins) -> None:  # noqa: F811
    # given CC1 owned by the procurement head (U5) and a request by the storekeeper that takes it over 100%
    no = _over_budget(db, "U4", "U5")
    owner = _owner_login(db, "pur", db.info["sfx"], "Procure Vikram")

    # when it is submitted, then the owner is added after the manager the rules name
    assert _submit(db, no).approvers == ["U3", "U5"]
    assert _steps(db, no)[1] == ("U5", "budget_owner")
    slug = db.info["slug"]

    # and the manager decides without a reason, as before
    assert workflow.approve(db, slug, no, logins.stores) == "submitted"

    # but the owner cannot approve without writing why, and can once they do
    with pytest.raises(workflow.ApprovalError, match="write the reason"):
        workflow.approve(db, slug, no, owner)
    assert _row(db, no)["status"] == "submitted"
    assert workflow.approve(db, slug, no, owner, "Needed for the shutdown; Finance agreed") == "approved"
    assert _row(db, no)["status"] == "approved"


def test_the_requester_is_never_the_budget_owner(db: Session) -> None:  # noqa: F811
    # given the cost centre's owner (U5) asks for the request: the department head (U3) takes the owner's place
    no = _over_budget(db, "U5", "U5")

    result = _submit(db, no)

    assert "U5" not in result.approvers
    assert _steps(db, no)[-1] == ("U3", "budget_owner")


def test_an_owner_already_in_the_chain_decides_once_and_writes_the_reason(db: Session, logins: Logins) -> None:  # noqa: F811
    # given the stores head (U3) owns CC1 and is already the manager step of the storekeeper's request
    no = _over_budget(db, "U4", "U3")

    assert _submit(db, no).approvers == ["U3"]

    with pytest.raises(workflow.ApprovalError, match="write the reason"):
        workflow.approve(db, db.info["slug"], no, logins.stores)
    assert workflow.approve(db, db.info["slug"], no, logins.stores, "Agreed with the plant head") == "approved"


def test_between_90_and_100_percent_there_is_only_a_warning(db: Session, logins: Logins) -> None:  # noqa: F811
    # given 99.75% used with this request: warned, not over
    _budgets(db)
    db.execute(text("update cost_centre set owner_user = 'U5' where code = 'CC1'"))
    _ask(db, "R-A", "795000", cc="CC1", status="approved")
    no = _ask(db, "R-1", "3000", cc="CC1")

    result = _submit(db, no)

    # then it is not sent to the owner, and the note carries the warning
    assert result.status == "approved" and not _steps(db, no)
    assert "nearly used up" in _row(db, no)["decision_reason"]


def test_a_budget_that_turns_over_after_submission_brings_the_owner_in_at_the_last_approval(
    db: Session,
    logins: Logins,  # noqa: F811
) -> None:
    # given a request that fits when it is submitted (manager step only), CC1 owned by U5
    _budgets(db)
    db.execute(text("update cost_centre set owner_user = 'U5' where code = 'CC1'"))
    no = _ask(db, "R-1", "20000", cc="CC1")
    db.execute(text("update request set requester = 'U4' where no = :n"), {"n": no})
    db.commit()
    assert _submit(db, no).approvers == ["U3"]

    # when other requests use the budget up before the manager decides
    _ask(db, "R-A", "795000", cc="CC1", status="approved")

    # then approving the last step does not approve the request: the owner gets a step of their own
    assert workflow.approve(db, db.info["slug"], no, logins.stores) == "submitted"
    assert _steps(db, no) == [("U3", "manager"), ("U5", "budget_owner")]
    owner = _owner_login(db, "pur", db.info["sfx"], "Procure Vikram")
    assert workflow.approve(db, db.info["slug"], no, owner, "Budget topped up by Finance") == "approved"


def test_the_budget_owner_step_is_audited_with_the_reason(db: Session, logins: Logins) -> None:  # noqa: F811
    no = _over_budget(db, "U4", "U3")
    _submit(db, no)

    workflow.approve(db, db.info["slug"], no, logins.stores, "Approved over budget")

    audit = db.execute(
        text("select reason, after from audit_event where action = 'request.approve' and entity_id = :n"), {"n": no}
    ).one()
    assert audit[0] == "Approved over budget" and "Over budget" in audit[1]["budget"]
    assert sod.user(logins.stores).kind == "user"
