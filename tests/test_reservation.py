"""Reservation and issue (WP7): two confirmations at once never set the same stock aside twice, a change or a cancel of
the ERP's demand recomputes what is set aside, and a company whose ERP owns the shelf gets its reservation as advice it is
told about (Q2: advisory and posted). The issue stays a separate, partial step.

The scenarios run on the main demo company, Apex Pumps, on the fixture `test_material_requests.py` keeps (one reset for
the module, its own demand taken out before each test)."""

import threading
from collections.abc import Callable
from decimal import Decimal
from typing import Any

import pytest
from sqlalchemy import text
from sqlalchemy.orm import Session
from stock_check_support import confirm_all
from test_material_requests import MO1, Apex, _orders, apex, company  # noqa: F401 - fixtures for this module

from p2p.platform import routing
from p2p.platform.sod import user
from p2p.requests import material, reservation, stock_check

D = Decimal
PLACE = "PLT-CKN"


@pytest.fixture(autouse=True)
def _platform_owns_the_shelf(apex: Apex) -> None:
    """Every scenario starts where the demo company does: the platform owns the shelf."""
    apex.db.rollback()
    apex.db.execute(text("delete from org_setting where key = 'inventory_owner'"))
    apex.db.commit()


def _lines(apex: Apex, mr_no: str) -> dict[str, tuple[Decimal, Decimal, Decimal, Decimal]]:
    """item -> (need, set aside, issued, requested) for one material request."""
    apex.db.rollback()
    rows = apex.db.execute(
        text(
            "select item_code, need_qty, reserved_qty, issued_qty, requested_qty from material_request_cover "
            "where mr_no = :n"
        ),
        {"n": mr_no},
    )
    return {r[0]: (r[1], r[2], r[3], r[4]) for r in rows}


def _id(apex: Apex, no: str) -> int:
    return int(apex.db.execute(text("select id from stock_check where no = :n"), {"n": no}).scalar_one())


def _check(apex: Apex) -> None:
    """Propose and confirm, as the storekeeper working the screen does."""
    material.store_check(apex.db, user(apex.uid("store")), tenant=apex.slug)
    confirm_all(apex.db, user(apex.uid("store")), tenant=apex.slug)


def _together(apex: Apex, calls: list[Callable[[Session], Any]]) -> list[Any]:
    """Run the calls at the same moment, each on its own session, and answer what each returned or the error it raised."""
    gate = threading.Barrier(len(calls))
    answers: list[Any] = [None] * len(calls)

    def go(i: int) -> None:
        with Session(routing.engine_for(apex.slug)) as mine:
            gate.wait(timeout=30)
            try:
                answers[i] = calls[i](mine)
            except Exception as exc:  # noqa: BLE001 - a refusal and a crash are both answers to report
                mine.rollback()
                answers[i] = exc

    threads = [threading.Thread(target=go, args=(i,)) for i in range(len(calls))]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=300)
    return answers


def _never_more_than_the_shelf(apex: Apex) -> None:
    """No line holds more than it needs, no place more than its usable stock less safety, and none above its own need."""
    apex.db.rollback()
    over = apex.db.execute(
        text(
            "select l.item_code, sum(l.reserved_qty), coalesce(max(s.on_hand), 0), coalesce(max(il.safety_stock), 0) "
            "from material_request_line l left join stock_level s on s.item_code = l.item_code "
            "and s.location_code = l.location_code left join item_location il on il.item_code = l.item_code "
            "and il.location_code = l.location_code where l.status = 'open' group by l.item_code "
            "having sum(l.reserved_qty) > coalesce(max(s.on_hand), 0) - coalesce(max(il.safety_stock), 0)"
        )
    ).all()
    assert over == []
    over_line = apex.db.execute(
        text("select count(*) from material_request_line where reserved_qty + issued_qty > need_qty")
    ).scalar_one()
    assert over_line == 0


# ---- two confirmations at once ------------------------------------------------------------------


def test_two_storekeepers_confirming_one_check_at_once_set_the_stock_aside_once(apex: Apex) -> None:
    # given MO-1 loaded and one proposal waiting
    _orders(apex, {"MO-1": ("2026-12-05", MO1)})
    material.store_check(apex.db, user(apex.uid("store")), tenant=apex.slug)
    (proposal,) = stock_check.pending(apex.db)
    check_id = _id(apex, str(proposal["no"]))
    store = user(apex.uid("store"))
    apex.db.rollback()

    # when two storekeepers confirm it at the same moment
    answers = _together(
        apex,
        [
            lambda db: stock_check.confirm(db, store, check_id, tenant=apex.slug),
            lambda db: stock_check.confirm(db, store, check_id, tenant=apex.slug),
        ],
    )

    # then one confirms it and the other is refused: either the check is no longer waiting for a person, or the stock
    # moved while it was confirming, which is the "sees a stale check" of the acceptance criterion (A15). Either way the
    # second one booked nothing: a confirmation whose figures are unchanged has nothing to set aside, and one whose
    # figures moved is superseded before it reserves.
    done = [a for a in answers if isinstance(a, dict)]
    refused = [a for a in answers if isinstance(a, stock_check.StockCheckError)]
    assert len(done) == 1 and len(refused) == 1, answers
    assert {item: D(qty) for item, qty in done[0]["set_aside"].items()} == {
        "RM-03": D(50),
        "RM-06": D(40),
        "RM-08": D(50),
        "PK-01": D(20),
    }

    # and the shelf is set aside once, with one purchase request for what is short
    apex.db.rollback()
    mr = str(apex.db.execute(text("select no from material_request where order_no = 'MO-1'")).scalar_one())
    once = {
        "RM-01": (D(50), D(0), D(0), D(50)),
        "RM-03": (D(50), D(50), D(0), D(0)),
        "RM-06": (D(100), D(40), D(0), D(60)),
        "RM-08": (D(90), D(50), D(0), D(40)),
        "PK-01": (D(50), D(20), D(0), D(30)),
    }
    assert _lines(apex, mr) == once
    assert apex.db.execute(text("select count(*) from request")).scalar_one() == 1
    # and the replacement check the refusal proposed, once worked, sets nothing more aside
    confirm_all(apex.db, store, tenant=apex.slug)
    assert _lines(apex, mr) == once
    assert apex.db.execute(text("select count(*) from request")).scalar_one() == 1
    _never_more_than_the_shelf(apex)


def test_two_checks_on_one_shelf_never_set_the_same_stock_aside_twice(apex: Apex) -> None:
    # given 60 impellers on the shelf and two orders of 50 each (the sooner needed 1 December, the later 20 December),
    # each with its own proposal; the proposal already gives the sooner one the stock, earliest need-by first
    later = _orders(apex, {"MO-20": ("2026-12-20", [("RM-03", "50")])}).material_requests[0]
    sooner = _orders(apex, {"MO-21": ("2026-12-01", [("RM-03", "50")])}).material_requests[0]
    material.store_check(apex.db, user(apex.uid("store")), tenant=apex.slug)
    checks = {str(c["mr_no"]): _id(apex, str(c["no"])) for c in stock_check.pending(apex.db)}
    assert sorted(checks) == sorted([later, sooner])
    store = user(apex.uid("store"))
    apex.db.rollback()

    # when both are confirmed at the same moment
    answers = _together(
        apex,
        [
            lambda db: stock_check.confirm(db, store, checks[later], tenant=apex.slug),
            lambda db: stock_check.confirm(db, store, checks[sooner], tenant=apex.slug),
        ],
    )

    # then either both are worked in turn, or the one that came second is told its figures moved (A15's stale check);
    # nothing is ever set aside twice
    assert all(isinstance(a, dict) or isinstance(a, stock_check.Stale) for a in answers), answers
    apex.db.rollback()
    assert sum(_lines(apex, mr)["RM-03"][1] for mr in (later, sooner)) <= D(60)
    _never_more_than_the_shelf(apex)

    # and once the storekeeper has worked every proposal and its replacement, the shelf is given out exactly once, the
    # sooner order first, and the later one buys the 40 it cannot have
    confirm_all(apex.db, store, tenant=apex.slug)
    held = {mr: _lines(apex, mr)["RM-03"] for mr in (later, sooner)}
    assert (held[sooner][1], held[later][1]) == (D(50), D(10))
    assert held[later][3] == D(40)
    _never_more_than_the_shelf(apex)


# ---- the demand changes or is cancelled ------------------------------------------------------------


def test_an_erp_change_that_asks_for_more_sets_more_aside_and_buys_only_the_difference(apex: Apex) -> None:
    # given MO-7 for 50 impellers, all 50 set aside from the 60 on the shelf
    mr = _orders(apex, {"MO-7": ("2026-12-05", [("RM-03", "50")])}).material_requests[0]
    _check(apex)
    assert _lines(apex, mr)["RM-03"] == (D(50), D(50), D(0), D(0))

    # when the ERP sends the order again needing 70
    _orders(apex, {"MO-7": ("2026-12-05", [("RM-03", "70")])})

    # then the change proposes a fresh check and nothing moves until a storekeeper confirms it
    assert _lines(apex, mr)["RM-03"][1] == D(50)
    assert stock_check.pending(apex.db, mr_no=mr)
    confirm_all(apex.db, user(apex.uid("store")), tenant=apex.slug)

    # and then the 10 left on the shelf are set aside and only the 10 nothing covers is bought
    assert _lines(apex, mr)["RM-03"] == (D(70), D(60), D(0), D(10))
    bought = apex.db.execute(text("select sum(qty) from request_line where item_code = 'RM-03'")).scalar()
    assert D(bought) == D(10)
    _never_more_than_the_shelf(apex)


def test_an_erp_change_that_asks_for_less_releases_the_extra_for_the_next_order(apex: Apex) -> None:
    # given MO-7 holding 50 impellers and MO-9 (needed later) holding the 10 left
    first = _orders(apex, {"MO-7": ("2026-12-05", [("RM-03", "50")])}).material_requests[0]
    _check(apex)
    second = _orders(apex, {"MO-9": ("2026-12-09", [("RM-03", "30")])}).material_requests[0]
    _check(apex)
    assert (_lines(apex, first)["RM-03"][1], _lines(apex, second)["RM-03"][1]) == (D(50), D(10))

    # when the ERP cuts MO-7 to 20
    _orders(apex, {"MO-7": ("2026-12-05", [("RM-03", "20")])})

    # then what it no longer needs is given back at once, and nothing else is touched
    assert _lines(apex, first)["RM-03"] == (D(20), D(20), D(0), D(0))
    assert _lines(apex, second)["RM-03"][1] == D(10)

    # when the storekeeper confirms the check the change proposed, the freed stock goes to MO-9 up to what it lacks
    confirm_all(apex.db, user(apex.uid("store")), tenant=apex.slug)
    assert _lines(apex, second)["RM-03"] == (D(30), D(30), D(0), D(0))
    assert _lines(apex, first)["RM-03"][1] == D(20)
    _never_more_than_the_shelf(apex)


def test_a_cancel_releases_exactly_what_was_set_aside_and_leaves_the_next_order_alone(apex: Apex) -> None:
    # given two orders on one shelf, the sooner holding 50 and the later holding the 10 left
    first = _orders(apex, {"MO-7": ("2026-12-05", [("RM-03", "50")])}).material_requests[0]
    _check(apex)
    second = _orders(apex, {"MO-9": ("2026-12-09", [("RM-03", "30")])}).material_requests[0]
    _check(apex)

    # when the first order is called off and the storekeeper confirms the check the cancel proposed
    material.cancel(apex.db, apex.uid("store"), first, "customer cancelled SO-1001", tenant=apex.slug)
    assert _lines(apex, first)["RM-03"][1] == D(0)  # released by the cancel itself
    confirm_all(apex.db, user(apex.uid("store")), tenant=apex.slug)

    # then exactly the 50 it held come free, the later order takes what it still lacks, and nothing is held twice
    on_hand = apex.db.execute(text("select on_hand from stock_level where item_code = 'RM-03'")).scalar_one()
    assert D(on_hand) == D(60)
    assert _lines(apex, second)["RM-03"] == (D(30), D(30), D(0), D(0))
    assert _lines(apex, first)["RM-03"][1] == D(0)
    _never_more_than_the_shelf(apex)


def test_the_issue_stays_a_separate_partial_step_of_the_reservation(apex: Apex) -> None:
    # given 50 impellers set aside for MO-7
    mr = _orders(apex, {"MO-7": ("2026-12-05", [("RM-03", "50")])}).material_requests[0]
    _check(apex)

    # when 20 are issued at production start
    assert material.issue(apex.db, apex.uid("store"), mr, {1: D(20)}) == {"RM-03": D(20)}

    # then the issue took 20 off the shelf and 30 stay set aside: a reservation is not an issue, and an issue is partial
    assert _lines(apex, mr)["RM-03"] == (D(50), D(30), D(20), D(0))
    on_hand = apex.db.execute(text("select on_hand from stock_level where item_code = 'RM-03'")).scalar_one()
    assert D(on_hand) == D(40)
    _never_more_than_the_shelf(apex)


# ---- a company whose ERP owns the shelf (Q2: advisory and posted) -----------------------------------


def _shelf_owner(apex: Apex, owner: str) -> None:
    apex.db.execute(text("delete from org_setting where key = 'inventory_owner'"))
    apex.db.execute(text("insert into org_setting (key, value) values ('inventory_owner', :v)"), {"v": owner})
    apex.db.commit()


def test_a_platform_owned_shelf_posts_nothing_to_an_erp(apex: Apex) -> None:
    # given the default: the platform owns the shelf
    assert reservation.mode(apex.db) == "platform"
    _orders(apex, {"MO-1": ("2026-12-05", MO1)})

    # when the check is confirmed, then the set-aside is a hold and nothing is handed to an ERP
    _check(apex)
    assert reservation.awaiting_erp(apex.db) == []
    assert apex.db.execute(text("select count(*) from reservation_post")).scalar_one() == 0


def test_an_erp_owned_shelf_hands_the_set_aside_over_once(apex: Apex) -> None:
    # given the ERP owns the shelf
    _shelf_owner(apex, "erp")
    assert reservation.mode(apex.db) == "erp"
    _orders(apex, {"MO-1": ("2026-12-05", MO1)})

    # when the storekeeper confirms the check
    _check(apex)

    # then each line with something set aside is one piece of advice, waiting for the ERP
    advised = {(p.item_code, p.qty, p.state) for p in reservation.awaiting_erp(apex.db)}
    assert advised == {
        ("RM-03", D(50), "advised"),
        ("RM-06", D(40), "advised"),
        ("RM-08", D(50), "advised"),
        ("PK-01", D(20), "advised"),
    }
    # and handing the same advice over again writes nothing
    ids = [p.mr_line_id for p in reservation.awaiting_erp(apex.db)]
    assert reservation.post_advice(apex.db, user(apex.uid("store")), ids) == []
    assert len(reservation.awaiting_erp(apex.db)) == 4
    # every posting leaves its audit row, on the material request it advises for
    assert apex.db.execute(text("select count(*) from audit_event where action = 'reservation.post'")).scalar_one() == 1


def test_the_erp_closes_the_advice_and_a_later_change_opens_it_again(apex: Apex) -> None:
    # given a confirmed check on an ERP-owned shelf
    _shelf_owner(apex, "erp")
    mr = _orders(apex, {"MO-7": ("2026-12-05", [("RM-03", "50")])}).material_requests[0]
    _check(apex)
    (posting,) = reservation.awaiting_erp(apex.db)

    # when the connector has handed it over and the ERP answers with its own reference
    assert reservation.mark_posted(apex.db, posting.mr_line_id, "ERP-RES-0001")
    apex.db.commit()

    # then nothing waits for the ERP, and the row keeps what was posted and under which reference
    assert reservation.awaiting_erp(apex.db) == []
    state, ref, qty = apex.db.execute(
        text("select state, external_ref, qty from reservation_post where mr_line_id = :i"), {"i": posting.mr_line_id}
    ).one()
    assert (state, ref, D(qty)) == ("posted", "ERP-RES-0001", D(50))

    # when the shelf gives 10 back, the newer advice opens the posting again with the smaller figure
    reservation.release_latest(apex.db, user(apex.uid("store")), "RM-03", PLACE, D(10), "put on hold")
    apex.db.commit()
    (again,) = reservation.awaiting_erp(apex.db)
    assert (again.mr_line_id, again.qty, again.state) == (posting.mr_line_id, D(40), "advised")
    assert _lines(apex, mr)["RM-03"][1] == D(40)


def test_an_erp_owned_reservation_is_advice_and_moves_no_stock(apex: Apex) -> None:
    # given the ERP owns the shelf and MO-7 needs 50 impellers
    _shelf_owner(apex, "erp")
    mr = _orders(apex, {"MO-7": ("2026-12-05", [("RM-03", "50")])}).material_requests[0]
    before = apex.db.execute(text("select count(*) from stock_movement")).scalar_one()

    # when the check is confirmed
    _check(apex)

    # then no stock moved and the shelf is as it was: the platform advised the ERP, it took nothing
    assert apex.db.execute(text("select count(*) from stock_movement")).scalar_one() == before
    assert D(apex.db.execute(text("select on_hand from stock_level where item_code = 'RM-03'")).scalar_one()) == D(60)
    # and the platform still knows what its store has to issue for the order
    assert _lines(apex, mr)["RM-03"][1] == D(50)
    assert material.issue(apex.db, apex.uid("store"), mr, {1: D(50)}) == {"RM-03": D(50)}


def test_switching_the_shelf_back_to_the_platform_stops_the_postings(apex: Apex) -> None:
    # given one piece of advice made while the ERP owned the shelf
    _shelf_owner(apex, "erp")
    _orders(apex, {"MO-7": ("2026-12-05", [("RM-03", "50")])})
    _check(apex)
    assert reservation.awaiting_erp(apex.db)

    # when the platform takes the shelf back
    _shelf_owner(apex, "platform")
    _orders(apex, {"MO-9": ("2026-12-09", [("RM-03", "10")])})
    _check(apex)

    # then nothing more is posted, and the advice already given stays as the record of what the ERP was told
    assert len(reservation.awaiting_erp(apex.db)) == 1
    assert apex.db.execute(text("select count(*) from reservation_post")).scalar_one() == 1


@pytest.mark.parametrize(
    ("stored", "owner"), [("platform", "platform"), ("erp", "erp"), ("mirror", "platform"), ("", "platform")]
)
def test_the_mode_is_one_of_two_and_an_unknown_value_means_the_platform(apex: Apex, stored: str, owner: str) -> None:
    _shelf_owner(apex, stored)

    assert reservation.mode(apex.db) == owner
