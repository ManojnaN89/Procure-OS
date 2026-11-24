"""The store check a storekeeper confirms (D-4, brief 5.4): the proposal sets nothing aside and buys nothing; confirming
revalidates it; a correction may only lower a line; and one company never sees another's checks."""

import uuid
from decimal import Decimal

import pytest
from sqlalchemy import text
from sqlalchemy.orm import Session
from test_material_requests import APEX, MO1, Apex, _orders, apex, company  # noqa: F401 - fixtures

from p2p.platform import demo, routing, tenants, workspace_api
from p2p.platform.sod import user
from p2p.receiving.stock import post_count
from p2p.requests import material, stock_check

D = Decimal


def _propose(apex: Apex) -> list[dict[str, object]]:
    material.store_check(apex.db, user(apex.uid("store")), tenant=apex.slug)
    return stock_check.pending(apex.db)


def _line(check: dict[str, object], item: str) -> dict[str, object]:
    return next(ln for ln in check["lines"] if ln["item_code"] == item)  # type: ignore[index,union-attr]


def test_the_check_is_only_a_proposal(apex: Apex) -> None:
    # given MO-1 loaded: nothing is set aside yet
    _orders(apex, {"MO-1": ("2026-12-05", MO1)})

    # when the store check runs
    checks = _propose(apex)

    # then one proposal shows the brief's figures and nothing was reserved or bought
    assert len(checks) == 1
    check = checks[0]
    assert {ln["item_code"]: ln["from_stock"] for ln in check["lines"]} == {
        "RM-01": "0.0000", "RM-03": "50.0000", "RM-06": "40.0000", "RM-08": "50.0000", "PK-01": "20.0000",
    }  # fmt: skip
    assert {ln["item_code"]: ln["uncovered"] for ln in check["lines"] if D(ln["uncovered"]) > 0} == {
        "RM-01": "50.0000", "RM-06": "60.0000", "RM-08": "40.0000", "PK-01": "30.0000",
    }  # fmt: skip
    assert apex.db.execute(text("select sum(reserved_qty) from material_request_line")).scalar() == 0
    assert apex.db.execute(text("select count(*) from request")).scalar() == 0


def test_confirming_sets_the_stock_aside_and_raises_the_draft_request(apex: Apex) -> None:
    _orders(apex, {"MO-1": ("2026-12-05", MO1)})
    (check,) = _propose(apex)

    done = stock_check.confirm(apex.db, user(apex.uid("store")), _id(apex, str(check["no"])), tenant=apex.slug)

    assert done["status"] == "confirmed"
    assert D(done["set_aside"]["RM-03"]) == D(50) and D(done["set_aside"]["RM-06"]) == D(40)
    assert len(done["requests"]) == 1
    total = apex.db.execute(text("select total_value from request where no = :n"), {"n": done["requests"][0]}).scalar()
    assert D(total) == D("72930.00")
    # nothing is submitted for the owner: the request waits for them
    assert (
        apex.db.execute(text("select status from request where no = :n"), {"n": done["requests"][0]}).scalar()
        == "draft"
    )
    assert stock_check.pending(apex.db) == []
    audited = set(apex.db.execute(text("select action from audit_event")).scalars())
    assert {"stock_check.propose", "stock_check.confirm"} <= audited


def test_a_check_whose_stock_moved_is_replaced_and_not_confirmed(apex: Apex) -> None:
    _orders(apex, {"MO-1": ("2026-12-05", MO1)})
    (check,) = _propose(apex)
    post_count(apex.db, apex.uid("store"), "RM-06", "PLT-CKN", D(10), "count found fewer bearings")

    with pytest.raises(stock_check.Stale):
        stock_check.confirm(apex.db, user(apex.uid("store")), _id(apex, str(check["no"])), tenant=apex.slug)

    status = apex.db.execute(text("select status from stock_check where no = :n"), {"n": check["no"]}).scalar()
    assert status == "superseded"
    (fresh,) = stock_check.pending(apex.db)
    assert _line(fresh, "RM-06")["from_stock"] == "10.0000"
    assert apex.db.execute(text("select sum(reserved_qty) from material_request_line")).scalar() == 0


def test_a_correction_lowers_the_line_and_can_never_raise_it(apex: Apex) -> None:
    _orders(apex, {"MO-1": ("2026-12-05", MO1)})
    (check,) = _propose(apex)
    line = _line(check, "RM-06")

    with pytest.raises(stock_check.StockCheckError):
        stock_check.correct(
            apex.db, user(apex.uid("store")), _id(apex, str(check["no"])), int(line["mr_line_id"]), D(45), ""
        )
    with pytest.raises(stock_check.StockCheckError, match="only lower"):
        stock_check.correct(
            apex.db,
            user(apex.uid("store")),
            _id(apex, str(check["no"])),
            int(line["mr_line_id"]),
            D(45),
            "more on the shelf",
        )

    done = stock_check.correct(
        apex.db,
        user(apex.uid("store")),
        _id(apex, str(check["no"])),
        int(line["mr_line_id"]),
        D(30),
        "physical count shows 30",
    )

    assert D(done["from_stock"]) == D(30) and D(done["uncovered"]) == D(70)
    confirmed = stock_check.confirm(apex.db, user(apex.uid("store")), _id(apex, str(check["no"])), tenant=apex.slug)
    assert confirmed["status"] == "corrected"
    reserved = apex.db.execute(
        text("select reserved_qty from material_request_line where item_code = 'RM-06'"), {}
    ).scalar()
    assert D(reserved) == D(30)
    bought = apex.db.execute(text("select qty from request_line where item_code = 'RM-06'"), {}).scalar()
    assert D(bought) == D(70)


def test_another_company_never_sees_these_checks(apex: Apex) -> None:
    _orders(apex, {"MO-1": ("2026-12-05", MO1)})
    _propose(apex)
    other = "sc" + uuid.uuid4().hex[:8]
    demo.reset_company(demo.company("brightwave"), None, credentials=None, slug=other)
    try:
        with Session(routing.engine_for(other)) as db:
            theirs = stock_check.pending(db)
            ours = {(r["mr_no"], r["no"]) for r in stocks_of(apex)}
            # the second company has its own checks from its own import, and never one of the first company's
            assert theirs, "the brightwave reset proposes its own checks"
            assert not ({(r["mr_no"], r["no"]) for r in theirs} & ours)
            assert all(r["mr_no"].startswith("MR-BLR") for r in theirs)
    finally:
        routing.clear_engine_cache()
        tenants.drop_tenant(other)


def stocks_of(apex: Apex) -> list[dict[str, object]]:
    return stock_check.pending(apex.db)


def test_a_check_may_ask_for_the_request_to_go_for_approval(apex: Apex) -> None:
    # a manual check can say "send what is short for approval"; the proposal remembers it for the confirmation
    _orders(apex, {"MO-1": ("2026-12-05", MO1)})
    material.store_check(apex.db, user(apex.uid("store")), tenant=apex.slug, submit=True)
    (check,) = stock_check.pending(apex.db)

    done = stock_check.confirm(apex.db, user(apex.uid("store")), _id(apex, str(check["no"])), tenant=apex.slug)

    (no,) = done["requests"]
    assert apex.db.execute(text("select status from request where no = :n"), {"n": no}).scalar() == "submitted"


def test_the_store_sees_the_check_on_their_work(apex: Apex) -> None:
    # given a proposal waiting, the storekeeper's home lists it (it is what they must act on first)
    _orders(apex, {"MO-1": ("2026-12-05", MO1)})
    (check,) = _propose(apex)

    sections = workspace_api._store(apex.db)  # noqa: SLF001 - the role's own inbox builder

    section = next(s for s in sections if s["key"] == "store_checks")
    assert section["title"] == "Stock check to confirm"
    assert [r["id"] for r in section["rows"]] == [check["no"]]
    assert "#/store-check/" in section["rows"][0]["link"]
    # and the other store sections are still there (the first one is not dropped)
    assert {"to_receive", "inspections"} <= {s["key"] for s in sections}


def _id(apex: Apex, no: str) -> int:
    return int(apex.db.execute(text("select id from stock_check where no = :n"), {"n": no}).scalar_one())
