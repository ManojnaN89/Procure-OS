"""A request line split across cost centres: the parts add up to the line to the paisa, each part's budget is
checked where it is charged, the split is carried onto the order, and what is received is booked per part."""

import uuid
from collections.abc import Iterator
from dataclasses import dataclass
from decimal import Decimal

import pytest
from httpx import Response
from sqlalchemy import text
from sqlalchemy.orm import Session
from test_approvals import (
    PASSWORD,
    TODAY,
    Logins,
    _headers,
    _make_logins,
    _org,
    _request,
    client,
)

from p2p.approvals import budget, budget_ledger
from p2p.formulas import allocations as formula
from p2p.platform import routing, tenants, users
from p2p.platform.sod import Actor
from p2p.requests import structure

D = Decimal
BOT = Actor("service", "test")


# ---- the arithmetic ---------------------------------------------------------------------------


def test_two_parts_take_the_whole_line_and_the_last_takes_the_rounding() -> None:
    # 100.01 split 33.33/66.67 is 33.33 and 66.68: the parts add up to the line, never a paisa short
    assert formula.split(
        [formula.Part(pct=D("33.33")), formula.Part(pct=D("66.67"))],
        D("1"),
        D("100.01"),
    ) == [
        D("33.33"),
        D("66.68"),
    ]
    third = [
        formula.Part(qty=D("1")),
        formula.Part(qty=D("1")),
        formula.Part(qty=D("1")),
    ]
    assert formula.split(third, D("3"), D("10.00")) == [D("3.33"), D("3.33"), D("3.34")]
    assert formula.split(
        [formula.Part(pct=D("60")), formula.Part(pct=D("40"))], D("10"), D("1000")
    ) == [
        D("600.00"),
        D("400.00"),
    ]


def test_parts_that_do_not_add_up_are_refused() -> None:
    with pytest.raises(formula.AllocationError, match="not 100%"):
        formula.split(
            [formula.Part(pct=D("60")), formula.Part(pct=D("39.99"))], D("10"), D("100")
        )
    with pytest.raises(formula.AllocationError, match="the line is for"):
        formula.split([formula.Part(qty=D("6"))], D("10"), D("100"))
    with pytest.raises(formula.AllocationError, match="not both"):
        formula.split(
            [formula.Part(qty=D("5")), formula.Part(pct=D("50"))], D("10"), D("100")
        )
    with pytest.raises(formula.AllocationError, match="at least one allocation"):
        formula.split([], D("10"), D("100"))
    with pytest.raises(formula.AllocationError, match="more than zero"):
        formula.split(
            [formula.Part(pct=D("0")), formula.Part(pct=D("100"))], D("10"), D("100")
        )


def test_an_order_takes_each_parts_share_of_a_smaller_quantity() -> None:
    # 5 of the 10 asked for, at 12.00 the piece: 60.00 shared 60/40 is 36.00 and 24.00
    assert formula.split_value([D("30.00"), D("20.00")], D("60.00")) == [
        D("36.00"),
        D("24.00"),
    ]
    assert formula.split_value([D("1.00"), D("1.00"), D("1.00")], D("10.00")) == [
        D("3.33"),
        D("3.33"),
        D("3.34"),
    ]


# ---- a company with cost centres and budgets --------------------------------------------------


@dataclass
class Shop:
    slug: str
    db: Session
    logins: Logins
    other: int


@pytest.fixture(scope="module")
def shop(control_db: str) -> Iterator[Shop]:
    """One company for the module. CC1-CC6 are at the store; 5101 has a budget for CC1 and CC2, G2 for CC3 and CC4,
    so a test's budget figures are its own."""
    slug = "a9a" + uuid.uuid4().hex[:6]
    assert tenants.create_tenant(slug, load_reference=False).ok
    db = Session(routing.engine_for(slug))
    sfx = uuid.uuid4().hex[:6]
    _org(db, sfx)
    db.execute(text("delete from number_series where document_type in ('request')"))
    db.execute(
        text(
            "insert into number_series (document_type, prefix, scope, format, reset) values "
            "('request', 'PR', 'location', '{prefix}-{loc}-{fy4}-{seq:05d}', 'fy')"
        )
    )
    db.execute(
        text(
            "insert into location (code, name, is_stock_location) values ('WH-BLR', 'Store', true), ('HO', 'Office', false)"
        )
    )
    db.execute(text("insert into gl_account (code, name) values ('5101', 'Materials'), ('G2', 'Maintenance'), ('G3', 'Other')"))  # fmt: skip
    db.execute(
        text(
            "insert into cost_centre (code, name, location_code, department_code, active) values "
            "('CC1', 'Production', 'WH-BLR', 'LOG', true), ('CC2', 'Packing', 'WH-BLR', 'LOG', true), "
            "('CC3', 'Maintenance', 'WH-BLR', 'LOG', true), ('CC4', 'Utilities', 'WH-BLR', 'LOG', true), "
            "('CC5', 'Projects', 'WH-BLR', 'LOG', true), ('CC6', 'Workshop', 'WH-BLR', 'LOG', true), "
            "('CC9', 'Office', 'HO', 'FIN', true), ('CC10', 'Office stores', 'HO', 'LOG', true), "
            "('CC11', 'Plant finance', 'WH-BLR', 'FIN', true)"
        )
    )
    db.execute(
        text("insert into item_category (code, name) values ('BRG', 'Bearings')")
    )
    db.execute(
        text(
            "insert into item (code, name, category_code, base_uom, purchase_uom, active, stocked, standard_price, "
            "gst_rate_before, gst_rate_after) values "
            "('IT-1', 'Bearing', 'BRG', 'NOS', 'NOS', true, true, 100, 18, 18), "
            "('IT-2', 'Grease', 'BRG', 'KG', 'KG', true, false, 50, 18, 18)"
        )
    )
    # 125 a month, so the eight months from April to November that a check counts come to 1,000
    for month in range(12):
        year, mon = (2026, 4 + month) if month < 9 else (2027, month - 8)
        for gl, centres in (("5101", ("CC1", "CC2")), ("G2", ("CC3", "CC4"))):
            for cc in centres:
                db.execute(
                    text(
                        "insert into budget (cost_centre_code, gl_code, period, amount, version, policy) "
                        "values (:c, :g, :p, 125, 1, 'warn')"
                    ),
                    {"c": cc, "g": gl, "p": f"{year}-{mon:02d}"},
                )
    db.execute(
        text(
            "insert into supplier (code, legal_name, status, state_code) values ('S1', 'Bearing Co', 'active', '27')"
        )
    )
    db.execute(text("update item set default_gl = 5101 where code = 'IT-2'"))
    db.execute(
        text("insert into item_category (code, name) values ('MRO', 'Maintenance')")
    )
    db.execute(
        text(
            "insert into item (code, name, category_code, base_uom, active, stocked, standard_price, default_gl, "
            "gst_rate_before, gst_rate_after) values ('IT-3', 'Workshop equipment', 'MRO', 'NOS', true, false, 100, "
            "5101, 18, 18)"
        )
    )
    db.commit()
    logins = _make_logins(slug, sfx)
    other = users.create_user(
        slug, f"pur{sfx}@x.example", PASSWORD, "Another requester", "Requester"
    )
    db.execute(
        text(
            "insert into user_role (user_id, role, scope_location) values (:u, 'Approver', 'HO')"
        ),
        {"u": other},
    )
    db.commit()
    yield Shop(slug, db, logins, other)
    db.close()
    routing.clear_engine_cache()


def _line(
    db: Session,
    no: str,
    *,
    qty: str = "1",
    price: str = "100",
    item: str | None = None,
    gl: str = "5101",
) -> str:
    """A draft request for one line at the given quantity and estimate."""
    _request(db, no, str(D(qty) * D(price)), requester="U4", kind="goods")
    db.execute(
        text(
            "update request_line set item_code = :i, qty = :q, est_price = :p, gl_code = :g, uom = 'NOS' "
            "where request_no = :n"
        ),
        {"i": item, "q": D(qty), "p": D(price), "g": gl, "n": no},
    )
    db.execute(
        text("update request set total_value = :t where no = :n"),
        {"t": D(qty) * D(price), "n": no},
    )
    db.commit()
    return no


def _two(cc1: str = "CC1", cc2: str = "CC2", gl: str = "5101") -> list[structure.Split]:
    """The 60/40 split a person types."""
    return [
        structure.Split(cost_centre_code=cc1, gl_code=gl, pct=D("60")),
        structure.Split(cost_centre_code=cc2, gl_code=gl, pct=D("40")),
    ]


def test_a_line_is_charged_sixty_forty_and_the_parts_add_up_to_the_paisa(
    shop: Shop,
) -> None:
    _line(shop.db, "ALLOC-1", qty="1", price="1000")

    got = structure.set_line(shop.db, shop.slug, "ALLOC-1", 1, _two(), BOT)

    assert [(a["cost_centre_code"], a["amount"]) for a in got] == [
        ("CC1", D("600.00")),
        ("CC2", D("400.00")),
    ]
    assert sum(a["amount"] for a in got) == D("1000.00")
    # a split line keeps no single cost centre of its own: its parts say where it goes
    assert (
        shop.db.execute(
            text(
                "select cost_centre_code from request_line where request_no = 'ALLOC-1'"
            )
        ).scalar()
        is None
    )
    event = shop.db.execute(
        text(
            "select actor_type, after from audit_event where action = 'request.allocate' and entity_id = 'ALLOC-1'"
        )
    ).one()
    assert event[0] == "service" and event[1]["total"] == "1000.00"


def test_one_part_puts_its_cost_centre_and_gl_on_the_line_too(shop: Shop) -> None:
    _line(shop.db, "ALLOC-2", qty="2", price="500")

    got = structure.set_line(
        shop.db,
        shop.slug,
        "ALLOC-2",
        1,
        [structure.Split(cost_centre_code="CC2", gl_code="5101", qty=D("2"))],
        BOT,
    )

    assert [a["amount"] for a in got] == [D("1000.00")]
    # everything that charges a line to one cost centre (the order, the budget ledger, the screens) still reads it
    assert shop.db.execute(text("select cost_centre_code, gl_code from request_line where request_no = 'ALLOC-2'")).one() == ("CC2", "5101")  # fmt: skip


@pytest.mark.parametrize(
    ("parts", "why"),
    [
        (
            [structure.Split(cost_centre_code="CC1", gl_code="5101", pct=D("60"))],
            "not 100%",
        ),
        (
            [structure.Split(cost_centre_code="CC1", gl_code="5101", qty=D("5"))],
            "the line is for",
        ),
        (
            [
                structure.Split(cost_centre_code="CC1", gl_code="5101", pct=D("50")),
                structure.Split(cost_centre_code="CC1", gl_code="5101", pct=D("50")),
            ],
            "same place twice",
        ),
        (
            [structure.Split(cost_centre_code="NOPE", gl_code="5101", pct=D("100"))],
            "does not exist",
        ),
        ([structure.Split(pct=D("100"))], "says where it is charged"),
    ],
    ids=[
        "under-100",
        "more-than-the-line",
        "same-place-twice",
        "unknown-cost-centre",
        "nowhere",
    ],
)
def test_a_split_that_does_not_add_up_or_names_nothing_is_refused(
    shop: Shop, parts: list[structure.Split], why: str, request: pytest.FixtureRequest
) -> None:
    no = f"ALLOC-3-{request.node.callspec.id}"
    _line(shop.db, no, qty="10", price="100")

    with pytest.raises(structure.StructureError, match=why):
        structure.set_line(shop.db, shop.slug, no, 1, parts, BOT)
    assert structure.allocations(shop.db, no) == []


def test_a_split_cannot_change_once_the_request_is_submitted(shop: Shop) -> None:
    _line(shop.db, "ALLOC-4", qty="1", price="100")
    shop.db.execute(text("update request set status = 'approved' where no = 'ALLOC-4'"))
    shop.db.commit()

    with pytest.raises(structure.StructureError, match="a new version"):
        structure.set_line(shop.db, shop.slug, "ALLOC-4", 1, _two(), BOT)


def test_the_database_refuses_parts_that_do_not_add_up_even_when_a_writer_says_so(
    shop: Shop,
) -> None:
    # a writer that ignores `structure` cannot leave a split that does not add up: the check is the database's
    _line(shop.db, "ALLOC-5", qty="10", price="100")
    structure.set_line(shop.db, shop.slug, "ALLOC-5", 1, _two(), BOT)

    shop.db.execute(
        text(
            "update pr_line_allocation set amount = 1 where request_no = 'ALLOC-5' and seq = 1"
        )
    )
    with pytest.raises(Exception, match="add up to"):
        shop.db.commit()
    shop.db.rollback()


# ---- the budget, per cost centre --------------------------------------------------------------


def test_each_part_is_checked_against_the_cost_centre_that_pays_it(shop: Shop) -> None:
    # 1,000 over two cost centres of 1,000 each: 600 and 400 fit, at 60% and 40% used
    _line(shop.db, "ALLOC-6", qty="1", price="1000")
    structure.set_line(shop.db, shop.slug, "ALLOC-6", 1, _two(), BOT)

    checks = budget.check_request(shop.db, "ALLOC-6", TODAY)

    assert {(c.gl_code, c.cost_centres, c.check.requested) for c in checks} == {
        ("5101", ("CC1",), D("600.00")),
        ("5101", ("CC2",), D("400.00")),
    }
    assert all(c.check.status == "ok" for c in checks)
    assert sum(c.check.requested for c in checks) == D("1000.00")  # to the paisa


def test_a_part_over_its_own_budget_is_over_and_the_check_names_the_part(
    shop: Shop,
) -> None:
    # 3,000 split 60/40 on two cost centres of 1,000: CC3 carries 1,800, CC4 1,200
    _line(shop.db, "ALLOC-7", qty="3", price="1000", gl="G2")
    structure.set_line(shop.db, shop.slug, "ALLOC-7", 1, _two("CC3", "CC4", "G2"), BOT)

    checks = budget.check_request(shop.db, "ALLOC-7", TODAY)

    by_cc = {c.cost_centres: c for c in checks}
    assert by_cc[("CC3",)].check.status == "over" and by_cc[
        ("CC3",)
    ].check.over_by == D("800.00")
    assert by_cc[("CC4",)].check.status == "over" and by_cc[
        ("CC4",)
    ].check.over_by == D("200.00")
    assert (
        by_cc[("CC3",)].allocations == ("1/1",)
        and by_cc[("CC3",)].what == "line 1 part 1"
    )
    assert "over budget" in budget.summary(checks).lower()


def test_a_split_line_is_counted_against_its_parts_while_it_waits(shop: Shop) -> None:
    # a submitted request holds its money per part: the view sees each part at its own cost centre
    _line(shop.db, "ALLOC-8", qty="2", price="1000", gl="G3")
    structure.set_line(shop.db, shop.slug, "ALLOC-8", 1, _two("CC5", "CC6", "G3"), BOT)
    shop.db.execute(text("update request set status = 'approved' where no = 'ALLOC-8'"))
    shop.db.commit()

    held = shop.db.execute(
        text(
            "select cost_centre_code, sum(amount) from budget_use where part = 'request' and request_no = 'ALLOC-8' "
            "group by 1 order by 1"
        )
    ).all()

    assert held == [("CC5", D("1200.00")), ("CC6", D("800.00"))]


# ---- onto the order, and onto the books -------------------------------------------------------


def _order(shop: Shop, no: str, *, qty: str, price: str) -> None:
    """An order for one line of `no`, the way `orders.service` makes it: the rows, then the carried split."""
    _line(shop.db, no, qty="10", price="100", item="IT-1")
    structure.set_line(
        shop.db,
        shop.slug,
        no,
        1,
        [
            structure.Split(cost_centre_code="CC1", gl_code="5101", qty=D("6")),
            structure.Split(cost_centre_code="CC2", gl_code="5101", qty=D("4")),
        ],
        BOT,
    )
    shop.db.execute(
        text(
            "insert into po (no, po_type, supplier_code, ship_to_location, status, taxable, total) "
            "values (:p, 'standard', 'S1', 'WH-BLR', 'approved', 0, 0)"
        ),
        {"p": "PO-" + no},
    )
    shop.db.execute(
        text(
            "insert into po_line (po_no, line_no, request_no, request_line_no, item_code, description, qty, uom, "
            "unit_price, gst_rate, taxable, status, gl_code, source) values "
            "(:p, 1, :n, 1, 'IT-1', 'Bearing', :q, 'NOS', :up, 18, 0, 'open', '5101', 'award')"
        ),
        {"p": "PO-" + no, "n": no, "q": D(qty), "up": D(price)},
    )
    shop.db.commit()


def test_the_order_carries_its_own_copy_of_the_split_at_its_own_quantity_and_price(
    shop: Shop,
) -> None:
    _order(shop, "CARRY-1", qty="5", price="120")

    carried = structure.carry_to_po(
        shop.db, "PO-CARRY-1", 1, "CARRY-1", 1, D("5"), D("120")
    )
    shop.db.commit()

    parts = structure.po_allocations(shop.db, "PO-CARRY-1", 1)
    assert carried == 2
    assert [(p["cost_centre_code"], p["qty"], p["amount"]) for p in parts] == [
        ("CC1", D("3.0000"), D("360.00")),
        ("CC2", D("2.0000"), D("240.00")),
    ]
    assert sum(p["amount"] for p in parts) == D("600.00")  # 5 at 120, to the paisa


def test_what_is_received_is_booked_against_each_part(shop: Shop) -> None:
    _order(shop, "CARRY-2", qty="5", price="120")
    structure.carry_to_po(shop.db, "PO-CARRY-2", 1, "CARRY-2", 1, D("5"), D("120"))
    shop.db.commit()

    got = budget_ledger.post_receipt(
        shop.db, "GR-1", "PO-CARRY-2", 1, D("5"), TODAY, BOT
    )
    shop.db.commit()

    rows = shop.db.execute(
        text(
            "select cost_centre_code, gl_code, allocation_seq, amount from budget_actual "
            "where po_no = 'PO-CARRY-2' order by allocation_seq"
        )
    ).all()
    assert rows == [("CC1", "5101", 1, D("360.00")), ("CC2", "5101", 2, D("240.00"))]
    assert sum(r[3] for r in rows) == D("600.00")  # what was accepted, to the paisa
    assert got is not None and got["amount"] == "360.00"


def test_the_cost_centre_a_manual_line_is_charged_to_is_derived_when_nobody_says(
    shop: Shop,
) -> None:
    _line(shop.db, "DERIVE-1", qty="1", price="10", item="IT-1")
    shop.db.execute(
        text(
            "update request_line set cost_centre_code = null where request_no = 'DERIVE-1'"
        )
    )
    shop.db.execute(
        text("update request set department_code = 'LOG' where no = 'DERIVE-1'")
    )
    shop.db.commit()

    # the first active cost centre of the line's department at the place it is delivered to
    assert structure.derived_cost_centre(shop.db, "DERIVE-1", 1) == "CC1"

    shop.db.execute(
        text(
            "update request_line set cost_centre_code = 'CC9' where request_no = 'DERIVE-1'"
        )
    )
    shop.db.commit()
    assert (
        structure.derived_cost_centre(shop.db, "DERIVE-1", 1) == "CC9"
    )  # what the person chose wins


def test_the_split_is_readable_in_one_sentence(shop: Shop) -> None:
    _line(shop.db, "ALLOC-9", qty="1", price="1000")
    structure.set_line(shop.db, shop.slug, "ALLOC-9", 1, _two(), BOT)

    assert (
        structure.spoken(shop.db, "ALLOC-9")
        == "split 2 parts across CC1, CC2 (₹ 1,000.00)"
    )


def test_every_change_of_the_split_is_in_the_audit_log_with_its_reason(
    shop: Shop,
) -> None:
    _line(shop.db, "ALLOC-10", qty="1", price="100")

    structure.set_line(
        shop.db,
        shop.slug,
        "ALLOC-10",
        1,
        _two(),
        BOT,
        reason="production and maintenance share this one",
    )

    assert (
        shop.db.execute(
            text(
                "select count(*) from role_permission where role = 'Requester' and action = 'request.allocate'"
            )
        ).scalar_one()
        == 1
    )
    event = shop.db.execute(
        text(
            "select reason, after from audit_event where action = 'request.allocate' and entity_id = 'ALLOC-10'"
        )
    ).one()
    assert event[0] == "production and maintenance share this one"
    assert len(event[1]["parts"]) == 2 and event[1]["total"] == "100.00"


def _parts(centre: str = "CC2", share: str = "40") -> list[dict[str, str]]:
    return [
        {"cost_centre_code": "CC1", "pct": "60"},
        {"cost_centre_code": centre, "pct": share},
    ]


def _post_form(shop: Shop, lines: list[dict[str, object]]) -> Response:
    return client.post(
        "/api/requisitions",
        headers=_headers(shop.slug, shop.logins.keeper, "Requester"),
        json={"lines": lines, "location": "WH-BLR", "need_by": "2026-11-20"},
    )


def _counts(db: Session) -> tuple[int, ...]:
    return tuple(
        db.execute(text(sql)).scalar_one()
        for sql in (
            "select count(*) from request",
            "select count(*) from request_line",
            "select count(*) from material_request",
            "select count(*) from demand_import",
            "select count(*) from material_requirement",
            "select count(*) from pr_line_allocation",
            "select count(*) from audit_event",
            "select coalesce(sum(last_seq), 0) from number_counter",
        )
    )


def test_a_later_invalid_split_rolls_back_the_entire_mixed_entry(shop: Shop) -> None:
    before = _counts(shop.db)
    response = _post_form(
        shop,
        [
            {"item_code": "IT-1", "qty": "1"},
            {"item_code": "IT-2", "qty": "10", "allocations": _parts()},
            {"item_code": "IT-3", "qty": "10", "allocations": _parts(share="39")},
        ],
    )
    assert response.status_code == 422 and "not 100%" in response.json()["detail"]
    assert _counts(shop.db) == before


def test_stock_lines_still_cannot_be_split_on_the_purchase_request_form(
    shop: Shop,
) -> None:
    response = _post_form(
        shop, [{"item_code": "IT-1", "qty": "10", "allocations": _parts()}]
    )
    assert (
        response.status_code == 422
        and "handled by the store" in response.json()["detail"]
    )


@pytest.mark.parametrize(
    ("centre", "why"), [("CC10", "delivery place"), ("CC11", "request department")]
)
def test_direct_pr_refuses_cost_centres_outside_its_scope(
    shop: Shop, centre: str, why: str
) -> None:
    response = _post_form(
        shop, [{"item_code": "IT-2", "qty": "10", "allocations": _parts(centre)}]
    )
    assert response.status_code == 422 and why in response.json()["detail"]


def test_direct_pr_allocation_scope_uses_header_place_when_line_has_none(
    shop: Shop,
) -> None:
    no = _line(shop.db, "ALLOC-HEADER")
    assert (
        shop.db.execute(
            text("select delivery_location from request_line where request_no = :n"),
            {"n": no},
        ).scalar_one()
        is None
    )
    parts = structure.set_line(
        shop.db, shop.slug, no, 1, _two(), BOT, restrict_to_request_scope=True
    )
    assert [part["cost_centre_code"] for part in parts] == ["CC1", "CC2"]


@pytest.mark.parametrize(
    ("fields", "why"),
    [
        ({"allocations": {}}, "must be a list"),
        ({"allocations": None}, "must be a list"),
        ({"allocations": ["CC1", "CC2"]}, "Each allocation needs"),
        (
            {"allocations": [{"cost_centre_code": "CC1", "pct": "100", "qty": "10"}]},
            "either",
        ),
        (
            {"allocations": [{"cost_centre_code": [], "pct": "100"}]},
            "needs a cost centre",
        ),
        ({"allocations": _parts(share="40.00001")}, "at most 4 decimal places"),
        (
            {
                "allocations": [
                    {"cost_centre_code": "CC1", "qty": "6.00001"},
                    {"cost_centre_code": "CC2", "qty": "3.99999"},
                ]
            },
            "at most 4 decimal places",
        ),
        ({"qty": "10.00001", "allocations": _parts()}, "at most 4 decimal places"),
        ({"qty": "1e99999", "allocations": _parts()}, "can be at most 100000"),
    ],
)
def test_direct_pr_rejects_malformed_allocations_and_extra_decimal_places(
    shop: Shop, fields: dict[str, object], why: str
) -> None:
    response = _post_form(shop, [{"item_code": "IT-2", "qty": "10", **fields}])
    assert response.status_code == 422 and why in response.json()["detail"]


def test_direct_pr_checks_split_budgets_and_protects_the_breakdown_on_both_aliases(
    shop: Shop,
) -> None:
    shop.db.execute(
        text(
            "insert into approval_rule (rule_code, document, min_value, max_value, category_code, department_code, "
            "spend_type, approver_chain, version, effective_from) "
            "values ('REQ-BRG', 'request', 0, 15000, 'BRG', 'LOG', 'opex', 'manager', 1, '2026-04-01')"
        )
    )
    shop.db.commit()
    response = _post_form(
        shop,
        [{"item_code": "IT-2", "qty": "10", "allocations": _parts(share="40.0000")}],
    )
    assert response.status_code == 200, response.text
    no = response.json()["id"]
    owner = _headers(shop.slug, shop.logins.keeper, "Requester")
    viewer = _headers(shop.slug, shop.logins.stores, "Approver")
    unrelated = _headers(shop.slug, shop.other, "Requester")
    submitted = client.post(f"/api/requisitions/{no}/submit", headers=owner)
    assert submitted.status_code == 200 and submitted.json()["status"] == "submitted", (
        submitted.text
    )
    approved = client.post(
        f"/api/requisitions/{no}/approve",
        headers=viewer,
        json={"comment": "Approved split"},
    )
    assert approved.status_code == 200 and approved.json()["status"] == "approved", (
        approved.text
    )
    assert shop.db.execute(
        text(
            "select actor_type, actor_id from audit_event where action = 'request.allocate' and entity_id = :n"
        ),
        {"n": no},
    ).one() == ("user", str(shop.logins.keeper))
    for alias in ("requisitions", "requests"):
        for authorised in (owner, viewer):
            detail = client.get(f"/api/{alias}/{no}", headers=authorised).json()
            assert detail["lines"][0]["allocations"] == [
                {"cost_centre_code": "CC1", "amount": "300.00"},
                {"cost_centre_code": "CC2", "amount": "200.00"},
            ]
            checks = detail["approval"]["budget"]
            assert {
                (c["gl_code"], c["holder"], c["requested"], tuple(c["allocations"]))
                for c in checks
            } == {
                ("5101", "cost centre CC1", "300.00", ("1/1",)),
                ("5101", "cost centre CC2", "200.00", ("1/2",)),
            }
        detail = client.get(f"/api/{alias}/{no}", headers=unrelated).json()
        assert detail["lines"][0]["allocations"] == []
        assert (
            detail["approval"]["budget"] == []
            and detail["approval"]["decision"] is None
        )


def test_copy_refuses_allocated_lines_without_creating_an_unsplit_draft(
    shop: Shop,
) -> None:
    no = _line(shop.db, "ALLOC-COPY")
    structure.set_line(shop.db, shop.slug, no, 1, _two(), BOT)
    owner = _headers(shop.slug, shop.logins.keeper, "Requester")
    before = _counts(shop.db)
    response = client.post(f"/api/requisitions/{no}/copy", headers=owner)
    assert (
        response.status_code == 409
        and "enter its allocations again" in response.json()["detail"]
    )
    assert _counts(shop.db) == before
    normal = _line(shop.db, "UNSPLIT-COPY")
    copied = client.post(f"/api/requisitions/{normal}/copy", headers=owner)
    assert copied.status_code == 200, copied.text
    for alias in ("requisitions", "requests"):
        detail = client.get(f"/api/{alias}/{copied.json()['id']}", headers=owner)
        assert (
            detail.status_code == 200 and detail.json()["lines"][0]["allocations"] == []
        )
