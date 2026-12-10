"""A deputy for the store check and for a draft request (WP3): a person on leave names someone to do that work for them,
only for the work the delegation covers and only while it runs. The deputy acts with the delegator's roles, so a store
role limited to one plant still cannot answer another plant's check on its own."""

import uuid
from datetime import date, timedelta
from decimal import Decimal

import pytest
from fastapi import HTTPException
from sqlalchemy import text
from test_material_requests import MO1, Apex, _orders, apex, company  # noqa: F401 - fixtures

from p2p.agents import intake
from p2p.approvals import deputies
from p2p.approvals import workflow as approvals
from p2p.formulas.calendar import business_today
from p2p.platform import permissions, users
from p2p.platform.sod import user
from p2p.requests import lifecycle, material, stock_check


def _today() -> date:
    """The business day this run is pinned to (the tests run on Friday 6 November 2026)."""
    return business_today()


@pytest.fixture(autouse=True)
def _no_delegation(apex: Apex) -> None:  # noqa: F811 - the fixture from test_material_requests
    """Every scenario starts with nobody standing in for anybody (the company is shared by the module)."""
    apex.db.execute(text("delete from delegation"))
    apex.db.commit()


@pytest.fixture
def deputy(apex: Apex) -> int:  # noqa: F811 - the fixture from test_material_requests
    """A login that may run the store check only at Sanand, and is not linked to a request of its own."""
    slug = apex.slug
    email = f"deputy.{uuid.uuid4().hex[:6]}@apexpumps.example"
    uid = users.create_user(slug, email, "correct horse battery", "Deputy", "Requester")
    users.grant_role(slug, uid, "Store", location="PLT-SND")
    # linked to a person of the organisation (the planner), so a delegation can name them
    apex.db.execute(text("update org_user set email = :e where code = 'U11'"), {"e": email})
    apex.db.commit()
    return uid


def _check(apex: Apex) -> int:  # noqa: F811
    material.store_check(apex.db, user(apex.uid("store")), tenant=apex.slug)
    (pending,) = stock_check.pending(apex.db)
    return int(apex.db.execute(text("select id from stock_check where no = :n"), {"n": pending["no"]}).scalar_one())


def test_a_deputy_is_named_for_the_work_they_may_do(apex: Apex, deputy: int) -> None:  # noqa: F811
    """The deputy must be able to do the work the delegation covers: a storekeeper cannot hand the check to a buyer."""
    buyer = apex.uid("buyer")
    with pytest.raises(deputies.DeputyError, match="run the store check"):
        deputies.name_deputy(
            apex.db,
            apex.slug,
            apex.uid("store"),
            "U03",
            _today(),
            _today() + timedelta(days=2),
            covers=["stock_check"],
        )
    assert buyer  # the buyer may buy, not run the store check
    with pytest.raises(deputies.DeputyError, match="approve requests and raise requests"):
        deputies.name_deputy(
            apex.db,
            apex.slug,
            apex.uid("store"),
            "U05",  # Finance pays and matches invoices; it neither approves nor raises requests
            _today(),
            _today() + timedelta(days=2),
            covers=["approvals", "draft_requests"],
        )
    made = deputies.name_deputy(
        apex.db, apex.slug, apex.uid("store"), "U11", _today(), _today() + timedelta(days=2),
        covers=["stock_check", "draft_requests"],
    )  # fmt: skip
    assert made > 0
    assert deputy
    mine = deputies.mine(apex.db, apex.uid("store"))
    assert mine[-1]["covers"] == ["stock_check", "draft_requests"]


def test_a_store_role_limited_to_one_plant_cannot_answer_another_plants_check(apex: Apex, deputy: int) -> None:  # noqa: F811
    _orders(apex, {"MO-1": ("2026-12-05", MO1)})
    check = _check(apex)
    with pytest.raises(HTTPException) as refused:
        stock_check.confirm(apex.db, user(deputy), check, tenant=apex.slug)
    assert refused.value.status_code == 403 and "PLT-CKN" in str(refused.value.detail)
    apex.db.rollback()


def test_a_deputy_answers_the_check_with_the_storekeepers_roles(apex: Apex, deputy: int) -> None:  # noqa: F811
    _orders(apex, {"MO-1": ("2026-12-05", MO1)})
    check = _check(apex)
    deputies.name_deputy(
        apex.db,
        apex.slug,
        apex.uid("store"),
        "U11",
        _today(),
        _today() + timedelta(days=2),
        covers=["stock_check"],
    )
    done = stock_check.confirm(apex.db, user(deputy), check, tenant=apex.slug)
    assert done["status"] == "confirmed"
    assert done["on_behalf_of"] == "U01"  # the storekeeper whose deputy they are
    row = apex.db.execute(
        text("select after from audit_event where action = 'stock_check.confirm' order by id desc limit 1")
    ).scalar_one()
    assert row["on_behalf_of"] == "U01"


def test_a_delegation_that_does_not_cover_the_check_does_not_let_them_answer(apex: Apex, deputy: int) -> None:  # noqa: F811
    _orders(apex, {"MO-1": ("2026-12-05", MO1)})
    check = _check(apex)
    deputies.name_deputy(
        apex.db,
        apex.slug,
        apex.uid("store"),
        "U11",
        _today(),
        _today() + timedelta(days=2),
        covers=["draft_requests"],
    )
    assert deputies.mine(apex.db, apex.uid("store"))[-1]["covers"] == ["draft_requests"]
    with pytest.raises(HTTPException) as refused:
        stock_check.confirm(apex.db, user(deputy), check, tenant=apex.slug)
    assert refused.value.status_code == 403
    apex.db.rollback()


def test_a_delegation_that_starts_tomorrow_does_not_cover_today(apex: Apex, deputy: int) -> None:  # noqa: F811
    _orders(apex, {"MO-1": ("2026-12-05", MO1)})
    check = _check(apex)
    deputies.name_deputy(
        apex.db, apex.slug, apex.uid("store"), "U11", _today() + timedelta(days=1), _today() + timedelta(days=3),
        covers=["stock_check"],
    )  # fmt: skip
    with pytest.raises(HTTPException) as refused:
        stock_check.confirm(apex.db, user(deputy), check, tenant=apex.slug)
    assert refused.value.status_code == 403
    apex.db.rollback()


def test_a_deputy_takes_a_request_back_for_the_person_who_raised_it(apex: Apex, deputy: int) -> None:  # noqa: F811
    """The deputy may withdraw the requester's draft while the delegation runs, and the audit says whose it was."""
    requester = user(apex.uid("production"))
    made = intake.create_from_form(
        apex.db,
        apex.uid("production"),
        # a service need is a draft immediately; a stocked need would wait for the store check (A5/M10); five
        # calibrations are above the automatic limit, so the request waits for the manager
        [("SV-01", Decimal(5))],
        _today() + timedelta(days=14),
    )
    no = made.request_nos[0]
    approvals.submit(apex.db, apex.slug, no, requester)
    assert apex.db.execute(text("select status from request where no = :n"), {"n": no}).scalar() == "submitted"

    with pytest.raises(permissions.Refused, match="Only the person who raised"):
        lifecycle.withdraw(apex.db, apex.slug, no, deputy)
    apex.db.rollback()
    assert lifecycle.allowed(apex.db, no, deputy, apex.slug)["withdraw"] is False

    deputies.name_deputy(
        apex.db,
        apex.slug,
        apex.uid("production"),
        "U11",
        _today(),
        _today() + timedelta(days=2),
        covers=["draft_requests"],
    )
    assert lifecycle.allowed(apex.db, no, deputy, apex.slug)["withdraw"] is True
    assert lifecycle.withdraw(apex.db, apex.slug, no, deputy) == "draft"
    after = apex.db.execute(
        text("select after from audit_event where action = 'request.withdraw' order by id desc limit 1")
    ).scalar_one()
    assert after["on_behalf_of"] == "U01"
    assert apex.db.execute(text("select status from request where no = :n"), {"n": no}).scalar() == "draft"
