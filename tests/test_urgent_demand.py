"""An urgent need is never lost: a stopped line is an emergency request with a task to the buyer, a shortage is never
left out in silence (no price, or a store check replaced by nothing), and a store check that has nothing new is not
replaced. Worked on Apex Pumps with a stocked seal copied under another code, so no stock covers it."""

from datetime import date
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text
from stock_check_support import confirm_all
from test_material_requests import Apex, apex, company  # noqa: F401 - fixtures

from p2p.agents import intake
from p2p.formulas.calendar import BusinessCalendar, business_today
from p2p.main import app
from p2p.platform import exceptions
from p2p.platform.sod import user
from p2p.requests import material, shortage_cases, stock_check

client = TestClient(app)
D = Decimal
PLANT = "PLT-CKN"
NEED = date(2026, 12, 20)
ITEM = "RM-98"
UNPRICED = "RM-99"


@pytest.mark.parametrize(
    ("words", "priority"),
    [
        (
            "Urgently need 20 nos of mechanical seal for Chakan by 18 Dec, machine is down and line is stopped",
            "emergency",
        ),
        ("need 5 bearings, the line stopped this morning", "emergency"),
        ("breakdown of the coolant pump, need a seal", "emergency"),
        ("Emergency purchase of gloves", "emergency"),
        ("need 10 gloves asap", "urgent"),
        ("please arrange 10 gloves urgently", "urgent"),
        ("need 10 gloves next week", "normal"),
        ("the line stoppage report is attached, need 10 gloves", "normal"),
    ],
)
def test_the_words_of_a_request_say_whether_it_is_normal_urgent_or_an_emergency(words: str, priority: str) -> None:
    assert intake.priority_of(words) == priority


def _item(apex: Apex, code: str, price: str | None) -> None:
    apex.db.execute(text("create temp table if not exists fx_item as select * from item where false"))
    apex.db.execute(text("delete from fx_item"))
    apex.db.execute(text("insert into fx_item select * from item where code = 'RM-07'"))
    apex.db.execute(
        text("update fx_item set code = :c, name = :n, standard_price = :p"),
        {"c": code, "n": f"Seal {code}", "p": price},
    )
    apex.db.execute(text("insert into item select * from fx_item"))
    if (
        price is not None
    ):  # the same supplier prices as the seal it is copied from, so an emergency has someone to buy from
        columns = [
            c
            for (c,) in apex.db.execute(
                text(
                    "select column_name from information_schema.columns where table_name = 'price_record' and column_name <> 'id'"
                )
            )
        ]
        listed = ", ".join(columns)
        chosen = ", ".join(":c" if c == "item_code" else c for c in columns)
        apex.db.execute(
            text(f"insert into price_record ({listed}) select {chosen} from price_record where item_code = 'RM-07'"),  # noqa: S608
            {"c": code},
        )
    apex.db.commit()


@pytest.fixture
def world(apex: Apex) -> Apex:
    apex.db.execute(text("delete from task where kind = any(:k)"), {"k": list(shortage_cases.KINDS)})
    for code, price in ((ITEM, "100"), (UNPRICED, None)):
        if apex.db.execute(text("select 1 from item where code = :c"), {"c": code}).first() is None:
            _item(apex, code, price)
    apex.db.commit()
    return apex


def _stuck(apex: Apex, kind: str) -> list[exceptions.Stuck]:
    apex.db.rollback()
    return [s for s in exceptions.collect(apex.db, business_today(), BusinessCalendar.of()) if s.kind == kind]


def test_a_stopped_line_typed_on_the_form_becomes_an_emergency_purchase_request_with_a_task_for_the_buyer(
    world: Apex,
) -> None:
    # given a requester who marks a stocked item as an emergency and says what has stopped
    made = intake.create_from_form(
        world.db, world.uid("production"), [(ITEM, D(40))], NEED, PLANT, "Coolant pump seal failed, line stopped",
        today=business_today(), tenant=world.slug, priority="emergency",
    )  # fmt: skip
    (mr,) = made.material_request_nos
    assert (
        world.db.execute(text("select priority from material_request where no = :n"), {"n": mr}).scalar() == "emergency"
    )

    # when the store confirms its check
    confirm_all(world.db, tenant=world.slug)

    # then the purchase request it raised is an emergency one (so it takes the emergency buying route)
    ((no, priority),) = world.db.execute(text("select no, priority from request")).all()
    assert priority == "emergency"
    # and the buyer has a task for it, which the Exceptions screen lists
    task = world.db.execute(
        text("select title, assignee, status, payload from task where kind = 'emergency_request'")
    ).one()
    assert task.status == "open" and task.payload["request_no"] == no and "line stopped" in task.title
    (row,) = _stuck(world, "emergency_request")
    assert row.ref == no and row.act == "rfq.create"
    # and its line is on the emergency buying route
    page = client.get(f"/api/requisitions/{no}", headers=world.headers("director", "Manager"))
    assert page.status_code == 200, page.text
    assert [f["route"]["kind"] for f in page.json()["page"]["lines"].values()] == ["emergency"]


def test_an_emergency_typed_on_the_form_needs_a_reason_and_a_known_priority(world: Apex) -> None:
    args = (world.db, world.uid("production"), [(ITEM, D(1))], NEED, PLANT)
    with pytest.raises(intake.FormError, match="needs a reason"):
        intake.create_from_form(*args, None, today=business_today(), tenant=world.slug, priority="emergency")
    with pytest.raises(intake.FormError, match="Priority must be"):
        intake.create_from_form(*args, "x", today=business_today(), tenant=world.slug, priority="whenever")


def test_an_urgent_shortage_is_never_combined_into_a_draft_that_is_not(world: Apex) -> None:
    # given an ordinary shortage already waiting as a draft request
    intake.create_from_form(
        world.db,
        world.uid("production"),
        [(ITEM, D(40))],
        NEED,
        PLANT,
        "Seals",
        today=business_today(),
        tenant=world.slug,
    )
    confirm_all(world.db, tenant=world.slug)
    # when an urgent need for the same item arrives
    intake.create_from_form(
        world.db, world.uid("production"), [(ITEM, D(10))], NEED, PLANT, "Seals again", today=business_today(),
        tenant=world.slug, priority="urgent",
    )  # fmt: skip
    confirm_all(world.db, tenant=world.slug)
    # then it has its own request, marked urgent
    rows = world.db.execute(text("select priority from request order by no")).scalars().all()
    assert rows == ["normal", "urgent"]


def test_a_shortage_with_no_price_gives_the_buyer_a_task_until_a_request_is_raised(world: Apex) -> None:
    # given a stocked item that has never been bought and has no standard price
    made = intake.create_from_form(
        world.db, world.uid("production"), [(UNPRICED, D(12))], NEED, PLANT, "New shaft", today=business_today(),
        tenant=world.slug,
    )  # fmt: skip
    (mr,) = made.material_request_nos

    # when the store confirms the check: no purchase request can be estimated
    confirm_all(world.db, tenant=world.slug)
    assert world.db.execute(text("select count(*) from request")).scalar_one() == 0

    # then the buyer is told, on the Exceptions screen too
    task = world.db.execute(text("select status, payload from task where kind = 'unpriced_shortage'")).one()
    assert task.status == "open" and task.payload["mr_no"] == mr and task.payload["item_code"] == UNPRICED
    (row,) = _stuck(world, "unpriced_shortage")
    assert row.ref == f"{mr}/{UNPRICED}"

    # and the task is closed once the request is raised from Shortages
    world.db.rollback()
    material.buy_shortfall(world.db, user(world.uid("store")), world.slug, mr, UNPRICED, requester=None)
    assert world.db.execute(text("select status from task where kind = 'unpriced_shortage'")).scalar() == "done"


def test_a_store_check_replaced_by_nothing_leaves_a_task_for_the_shortage(
    world: Apex, monkeypatch: pytest.MonkeyPatch
) -> None:
    # given a store check proposed for a shortage
    made = intake.create_from_form(
        world.db,
        world.uid("production"),
        [(ITEM, D(40))],
        NEED,
        PLANT,
        "Seals",
        today=business_today(),
        tenant=world.slug,
    )
    (mr,) = made.material_request_nos
    (proposal,) = stock_check.pending(world.db, mr_no=mr)
    check_id = world.db.execute(text("select id from stock_check where no = :n"), {"n": proposal["no"]}).scalar_one()

    # when its line can no longer be worked (the demand is held elsewhere) as the storekeeper confirms it
    monkeypatch.setattr(stock_check, "_open_rows", lambda *a, **k: [])
    with pytest.raises(stock_check.Stale):
        stock_check.confirm(world.db, user(world.uid("manager")), check_id, tenant=world.slug)

    # then nobody is left in the dark: the buyer has a task naming the material request and the Exceptions screen lists it
    task = world.db.execute(text("select title, status from task where kind = 'shortage_dropped'")).one()
    assert task.status == "open" and mr in task.title and "20 Dec 2026" in task.title
    (row,) = _stuck(world, "shortage_dropped")
    assert row.ref == mr


def test_a_waiting_store_check_with_nothing_new_in_it_is_not_replaced_by_an_event(world: Apex) -> None:
    made = intake.create_from_form(
        world.db,
        world.uid("production"),
        [(ITEM, D(40))],
        NEED,
        PLANT,
        "Seals",
        today=business_today(),
        tenant=world.slug,
    )
    (mr,) = made.material_request_nos
    (first,) = stock_check.pending(world.db, mr_no=mr)

    # when a stock event at its place finds the same figures
    result = material.store_check(world.db, tenant=world.slug, places=[(ITEM, PLANT)], automatic=True)

    # then the same check still waits, and the run reports it
    (still,) = stock_check.pending(world.db, mr_no=mr)
    assert still["no"] == first["no"]
    assert [c["no"] for c in result.checks] == [first["no"]]
    assert world.db.execute(text("select count(*) from stock_check where status = 'superseded'")).scalar_one() == 0

    # but a receipt of some of it changes the figures, so the check is replaced
    world.db.execute(
        text(
            "insert into stock_movement (id, item_code, location_code, date, type, qty, ref_doc, source) "
            "values ('SM-GR-U1-1', :i, :l, :d, 'receipt', 12, 'GR-U1', 'platform')"
        ),
        {"i": ITEM, "l": PLANT, "d": business_today()},
    )
    world.db.commit()
    material.store_check(world.db, tenant=world.slug, places=[(ITEM, PLANT)], automatic=True)
    (replaced,) = stock_check.pending(world.db, mr_no=mr)
    assert replaced["no"] != first["no"]
