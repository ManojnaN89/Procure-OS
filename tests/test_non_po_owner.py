"""A bill without an order above Rs 50,000 on the Apex profile: Operations authorises it, the Manager approves it, and
nobody does both. A cost centre whose owner would leave such a bill with no approver is a setup warning."""

import uuid
from collections.abc import Iterator
from datetime import date
from decimal import Decimal

import pytest
from sqlalchemy import text
from sqlalchemy.orm import Session

from p2p.approvals import rules
from p2p.invoices import non_po
from p2p.platform import demo, readiness, routing, tenants

ON = date(2026, 11, 23)


@pytest.fixture(scope="module")
def apex(control_db: str, tmp_path_factory: pytest.TempPathFactory) -> Iterator[str]:
    slug = "no" + uuid.uuid4().hex[:8]
    demo.reset_company(
        demo.company("apex"), tmp_path_factory.mktemp("apex") / "d", credentials=None, slug=slug, state="setup"
    )
    yield slug
    routing.clear_engine_cache()
    tenants.drop_tenant(slug)


@pytest.fixture(scope="module", params=["brightwave", "veridian", "narmada"])
def other(request: pytest.FixtureRequest, control_db: str, tmp_path_factory: pytest.TempPathFactory) -> Iterator[str]:
    slug = "n" + request.param[:2] + uuid.uuid4().hex[:7]
    demo.reset_company(
        demo.company(request.param),
        tmp_path_factory.mktemp(request.param) / "d",
        credentials=None,
        slug=slug,
        state="setup",
    )
    yield slug
    routing.clear_engine_cache()
    tenants.drop_tenant(slug)


def test_the_other_shipped_companies_are_clean_but_for_brightwaves_cfo_owning_plant_administration(other: str) -> None:
    # Brightwave's CC-ADM is owned by its CFO, who is also the only approver of a bill above Rs 5,00,000 (NPO-03): the
    # warning is right and the company's data is the owner's to change (reported, 16 Dec). The rest have nothing to say.
    with Session(routing.engine_for(other)) as db:
        problems = _problems(db, other)
    if other.startswith("nbr"):
        assert len(problems) == 1 and "CC-ADM" in problems[0] and "NPO-03" in problems[0], problems
    else:
        assert problems == []


def _centre(db: Session, code: str) -> dict[str, object]:
    row = (
        db.execute(
            text(
                "select c.code, c.department_code, c.location_code, c.owner_user, d.head_user from cost_centre c "
                "left join department d on d.code = c.department_code where c.code = :c"
            ),
            {"c": code},
        )
        .mappings()
        .one()
    )
    return dict(row)


def _approvers(db: Session, centre: dict[str, object], authoriser: str, enterer: str) -> list[str]:
    rule = rules.find_rule(
        db, "non_po_invoice", Decimal("75000.00"), ON, department=str(centre["department_code"]),
        location=str(centre["location_code"]),
    )  # fmt: skip
    steps = rules.resolve_chain(
        db, rule.roles, requester=None, department=str(centre["department_code"]), on_date=ON,
        location=str(centre["location_code"]), exclude=frozenset({authoriser, enterer}),
    )  # fmt: skip
    return [s.approver for s in steps]


def _problems(db: Session, slug: str) -> list[str]:
    found = next(c for c in readiness.check(db, slug, group="setup").checks if c.code == "non_po_rules")
    return list(found.problems)


def test_a_bill_above_fifty_thousand_on_plant_administration_is_authorised_by_operations_and_approved_by_the_manager(
    apex: str,
) -> None:
    # given Apex's cost centre CC-ADM and a bill of Rs 75,000 entered by Finance (U05)
    with Session(routing.engine_for(apex)) as db:
        centre = _centre(db, "CC-ADM")
        # when the authoriser and the approvers are worked out the way the bill is
        authoriser = non_po.authoriser_for(db, centre, "U05")
        approvers = _approvers(db, centre, authoriser, "U05")
    # then Operations (U01) authorises, the Manager (U07) approves, and they are two different people
    assert centre["owner_user"] == "U01"
    assert authoriser == "U01"
    assert approvers == ["U07"]
    assert authoriser not in approvers


def test_the_manager_as_owner_would_leave_the_bill_with_no_approver_and_setup_says_so(apex: str) -> None:
    with Session(routing.engine_for(apex)) as db:
        assert _problems(db, apex) == []  # the Apex profile as made is clean
        db.execute(text("update cost_centre set owner_user = 'U07' where code = 'CC-ADM'"))
        db.commit()
        try:
            centre = _centre(db, "CC-ADM")
            authoriser = non_po.authoriser_for(db, centre, "U05")
            with pytest.raises(rules.ApprovalRuleError, match="only approver"):
                _approvers(db, centre, authoriser, "U05")  # nobody may both authorise and approve
            problems = _problems(db, apex)
        finally:
            db.execute(text("update cost_centre set owner_user = 'U01' where code = 'CC-ADM'"))
            db.commit()
    assert len(problems) == 1
    assert "CC-ADM" in problems[0] and "Vikram Joshi" in problems[0] and "NPO-02" in problems[0]
