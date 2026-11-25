"""Consolidation at sourcing (WP10, A11.2): who may wait for a better order, who may not, and the hold on them.

A seeded company has one item on one lane (item A at the Bengaluru store from S1), the order rule that approves an order
up to Rs 1,00,000 with no person, and the touchless gate set to automatic, so a line bought as a safe reorder really would
be issued without a buyer. The tests then prove the four rules of the candidate model: three lines within the window are
held on one proposal, an urgent or emergency line is never held, a contract or single-source line is never held, a
touchless line is held only when `consolidate_before_touchless` is on, and only lines within 21 days of the group's
earliest are one group. A rejected or lapsed proposal releases its lines, and two runs at once make one proposal.
"""

import uuid
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from datetime import date
from decimal import Decimal
from threading import Barrier

import pytest
from sqlalchemy import text
from sqlalchemy.orm import Session

from p2p.agents import autonomy
from p2p.platform import routing, sod, tenants
from p2p.sourcing import consolidation

D = Decimal
TODAY = date(2026, 11, 6)  # Friday, the business day the tests are pinned to


def _world(db: Session) -> None:
    """One item, one place, three active suppliers with their PAN, the order band and the automatic issue gate."""
    db.execute(text("insert into location (code, name, is_stock_location) values ('WH-BLR', 'Bengaluru store', true)"))
    db.execute(text("insert into item_category (code, name) values ('C1', 'Spares')"))
    db.execute(
        text(
            "insert into item (code, name, category_code, base_uom, purchase_uom, active, stocked, standard_price) "
            "values ('A', 'Bearing', 'C1', 'NOS', 'NOS', true, true, 100)"
        )
    )
    for code, status in (("S1", "active"), ("S2", "active"), ("S3", "active"), ("S4", "draft")):
        db.execute(
            text("insert into supplier (code, legal_name, status) values (:c, :n, :s)"),
            {"c": code, "n": f"Supplier {code}", "s": status},
        )
        db.execute(
            text(
                "insert into supplier_category (supplier_code, category_code, approved_from) "
                "values (:c, 'C1', '2024-01-01')"
            ),
            {"c": code},
        )
        db.execute(
            text(
                "insert into supplier_document (supplier_code, doc_type, number, issued_on, verified) "
                "values (:c, 'pan', 'X', '2020-01-01', true)"
            ),
            {"c": code},
        )
    # S5 is active but its PAN is missing, so no order may be placed with it
    db.execute(text("insert into supplier (code, legal_name, status) values ('S5', 'Supplier S5', 'active')"))
    db.execute(
        text(
            "insert into supplier_category (supplier_code, category_code, approved_from) values ('S5', 'C1', '2024-01-01')"
        )
    )
    db.execute(
        text(
            "insert into approval_rule (rule_code, document, min_value, max_value, category_code, department_code, "
            "spend_type, approver_chain, version, effective_from) values "
            "('PO-01', 'po', 0, 100000, 'ANY', 'ANY', 'ANY', 'auto', 1, '2024-11-01')"
        )
    )
    autonomy.configure(db, sod.user(1), "po.issue", level="auto")
    db.commit()


@pytest.fixture
def shop(control_db: str) -> Iterator[Session]:
    slug = "cf" + uuid.uuid4().hex[:8]
    assert tenants.create_tenant(slug, load_reference=False).ok
    try:
        with Session(routing.engine_for(slug)) as session:
            session.info["slug"] = slug
            _world(session)
            yield session
    finally:
        routing.clear_engine_cache()
        tenants.drop_tenant(slug)


def _line(
    db: Session,
    no: str,
    *,
    need: str = "2026-11-20",
    qty: str = "10",
    price: str = "100",
    est: str = "100",
    supplier: str = "S1",
    route: str = "reorder",
    method: str = "direct",
    contract: str | None = None,
    priority: str = "normal",
) -> None:
    """One approved request line already sourced: its request, its line and the decision the router made."""
    db.execute(
        text(
            "insert into request (no, ship_to_location, type, channel, status, priority, total_value) "
            "values (:n, 'WH-BLR', 'goods', 'form', 'approved', :p, :t)"
        ),
        {"n": no, "p": priority, "t": qty},
    )
    db.execute(
        text(
            "insert into request_line (request_no, line_no, item_code, qty, uom, need_by, est_price, category_code, "
            "status) values (:n, 1, 'A', :q, 'NOS', :need, :est, 'C1', 'sourcing')"
        ),
        {"n": no, "q": qty, "need": need, "est": est},
    )
    db.execute(
        text(
            "insert into sourcing_decision (request_no, line_no, method, supplier_code, contract_code, price, uom, "
            "reason, route, route_rule, checks, decided_on, line_value) values "
            "(:n, 1, :m, :s, :k, :pr, 'NOS', 'seeded', :r, 'buying_route v1', '[]'::jsonb, :d, :lv)"
        ),
        {
            "n": no,
            "m": method,
            "s": supplier,
            "k": contract,
            "pr": price,
            "r": route,
            "d": TODAY,
            "lv": D(qty) * D(price),
        },
    )
    db.commit()


def _three(db: Session) -> None:
    for no, need in (("PR-1", "2026-11-20"), ("PR-2", "2026-11-24"), ("PR-3", "2026-11-30")):
        _line(db, no, need=need)


def _switch(db: Session, value: str) -> None:
    db.execute(
        text(
            "insert into org_setting (key, value) values ('consolidate_before_touchless', :v) "
            "on conflict (key) do update set value = :v"
        ),
        {"v": value},
    )
    db.commit()


def _held(db: Session) -> list[str]:
    return list(
        db.execute(text("select request_no from consolidation_line where state = 'held' order by request_no")).scalars()
    )


# ---- the rule in force ------------------------------------------------------------------------


def test_the_company_rule_is_read_with_the_scope_inheritance_of_forward_buying(shop: Session) -> None:
    rule = consolidation.rule_for(shop, "A", "C1", "WH-BLR", TODAY)
    assert (rule.label, rule.version, rule.window_days, rule.group_days, rule.expiry_working_days) == (
        "company v1",
        1,
        21,
        5,
        2,
    )
    assert (rule.ordering_cost_per_po, rule.holding_cost_pct_pa) == (D("500.00"), D("18.0000"))
    # a category row fills what it states and inherits the rest from the company row
    shop.execute(
        text(
            "insert into consolidation_rule (version, category_code, effective_from, window_days) "
            "values (2, 'C1', '2026-11-01', 7)"
        )
    )
    shop.commit()
    narrow = consolidation.rule_for(shop, "A", "C1", "WH-BLR", TODAY)
    assert (narrow.label, narrow.window_days, narrow.group_days, narrow.ordering_cost_per_po) == (
        "company v1 + C1 v2",
        7,
        5,
        D("500.00"),
    )


# ---- who may wait -----------------------------------------------------------------------------


def test_three_lines_of_one_lane_are_proposed_and_held(shop: Session) -> None:
    _switch(shop, "on")
    _three(shop)

    got = consolidation.suggest(shop, TODAY)
    shop.commit()

    assert (len(got.proposals), got.held) == (1, 3)
    proposal = shop.execute(text("select * from consolidation_proposal")).mappings().one()
    assert (
        proposal["status"],
        proposal["item_code"],
        proposal["location_code"],
        proposal["supplier_code"],
        proposal["rule_version"],
    ) == ("proposed", "A", "WH-BLR", "S1", 1)
    assert proposal["options"] != {}  # A11.3 prices A/B/C/D/X; this step holds the group and keeps the figures
    assert sorted(proposal["options"]) == ["A", "B", "C", "D", "X"]
    assert proposal["recommended"] == "C"  # no freight on file: delivering each line when it is needed costs least
    assert proposal["saving"] == D("1000.00")
    assert proposal["price_basis"] == "last_paid"
    assert proposal["settings"]["rule"] == "company v1" and proposal["settings"]["window_days"] == 21
    assert _held(shop) == ["PR-1", "PR-2", "PR-3"]
    assert (
        shop.execute(
            text("select count(*) from audit_event where action = 'sourcing.consolidation_proposed'")
        ).scalar_one()
        == 1
    )

    # a line already held is not a candidate, and one live proposal per lane: a second run changes nothing
    again = consolidation.suggest(shop, TODAY)
    shop.commit()
    assert (again.proposals, again.held) == ([], 0)
    assert shop.execute(text("select count(*) from consolidation_proposal")).scalar_one() == 1
    assert len(_held(shop)) == 3


def test_an_urgent_or_an_emergency_line_is_never_held(shop: Session) -> None:
    _switch(shop, "on")
    _three(shop)
    _line(shop, "PR-U", priority="urgent")
    _line(shop, "PR-E", route="emergency")
    shop.commit()

    got = consolidation.suggest(shop, TODAY)
    shop.commit()

    reasons = {e.request_no: e.reason for e in got.excluded}
    assert reasons["PR-U"] == "urgent: never held for a saving"
    assert reasons["PR-E"] == "emergency: never held for a saving"
    assert _held(shop) == ["PR-1", "PR-2", "PR-3"]  # the urgent lines were left out of the group


def test_a_contract_or_a_single_source_line_is_never_held(shop: Session) -> None:
    _switch(shop, "on")
    _line(shop, "PR-K", route="contract", method="contract", contract="K-ACTIVE")
    _line(shop, "PR-S", route="single_source")
    shop.commit()

    got = consolidation.suggest(shop, TODAY)
    shop.commit()

    assert {e.request_no: e.reason for e in got.excluded} == {
        "PR-K": "on contract K-ACTIVE: the price is fixed",
        "PR-S": "single source: nobody else may be asked",
    }
    assert got.proposals == [] and _held(shop) == []


def test_a_supplier_that_cannot_be_used_is_never_held(shop: Session) -> None:
    _switch(shop, "on")
    _line(shop, "PR-D", supplier="S4")  # a prospect: its award waits for its activation
    _line(shop, "PR-N", supplier="S5")  # active, but its PAN is missing
    shop.commit()

    got = consolidation.suggest(shop, TODAY)
    shop.commit()

    reasons = {e.request_no: e.reason for e in got.excluded}
    assert reasons["PR-D"] == "supplier S4 is draft: it cannot be ordered yet"
    assert reasons["PR-N"].startswith("supplier S5 cannot be used: ") and "PAN card is missing" in reasons["PR-N"]
    assert got.proposals == [] and _held(shop) == []


def test_a_touchless_lane_is_held_only_when_the_switch_is_on(shop: Session) -> None:
    _three(shop)
    assert consolidation.hold_touchless(shop) is False  # the default

    # with the switch off the three lines really would be issued without a buyer, so none is held
    found = consolidation.candidates(shop, TODAY)
    assert found.lanes == []
    assert {e.reason for e in found.excluded} == {"issued without a buyer under the touchless policy"}
    got = consolidation.suggest(shop, TODAY)
    shop.commit()
    assert (got.proposals, got.held, _held(shop)) == ([], 0, [])

    # the same line, read as a candidate, passes the touchless tests: only the switch kept it from waiting
    _switch(shop, "on")
    (lane,) = consolidation.candidates(shop, TODAY).lanes
    alone, why = consolidation.would_be_touchless(shop, lane.lines[0], TODAY)
    assert alone is True, why

    held = consolidation.suggest(shop, TODAY)
    shop.commit()
    assert held.held == 3


def test_only_lines_within_the_window_of_the_earliest_are_one_group(shop: Session) -> None:
    _switch(shop, "on")
    _line(shop, "PR-1", need="2026-11-20")
    _line(shop, "PR-2", need="2026-12-11")  # exactly 21 days after the first
    _line(shop, "PR-3", need="2026-12-12")  # 22 days after it
    shop.commit()

    got = consolidation.suggest(shop, TODAY)
    shop.commit()

    assert (len(got.proposals), got.held) == (1, 2)
    assert _held(shop) == ["PR-1", "PR-2"]
    assert any("only one line" in note and "PR-3" in note for note in got.skipped)


# ---- letting go -------------------------------------------------------------------------------


def test_a_rejected_proposal_frees_its_lines_and_a_new_one_may_be_made(shop: Session) -> None:
    _switch(shop, "on")
    _three(shop)
    first = consolidation.suggest(shop, TODAY).proposals[0]
    shop.commit()

    released = consolidation.reject(shop, first, sod.user(1), "buy them now")

    assert released == 3
    assert shop.execute(text("select status from consolidation_proposal where id = :i"), {"i": first}).scalar() == (
        "rejected"
    )
    assert _held(shop) == []
    assert shop.execute(text("select count(*) from consolidation_line where state = 'released'")).scalar_one() == 3

    again = consolidation.suggest(shop, TODAY)
    shop.commit()
    assert again.held == 3 and again.proposals != [first]


def test_a_proposal_lapses_after_its_working_days_and_frees_its_lines(shop: Session) -> None:
    _switch(shop, "on")
    _three(shop)
    (proposal,) = consolidation.suggest(shop, TODAY).proposals
    shop.commit()

    assert consolidation.lapse_expired(shop, TODAY) == []  # the day it was made
    assert consolidation.lapse_expired(shop, date(2026, 11, 9)) == []  # Monday, one working day later
    assert consolidation.lapse_expired(shop, date(2026, 11, 10)) == [proposal]  # two working days later

    assert shop.execute(
        text("select status, decision_reason from consolidation_proposal where id = :i"), {"i": proposal}
    ).one() == ("lapsed", "not confirmed within 2 working days")
    assert _held(shop) == []
    assert (
        shop.execute(
            text("select count(*) from audit_event where action = 'sourcing.consolidation_lapsed'")
        ).scalar_one()
        == 1
    )


def test_two_concurrent_runs_make_one_proposal(shop: Session) -> None:
    _switch(shop, "on")
    _three(shop)
    shop.commit()
    slug = shop.info["slug"]
    start = Barrier(2)  # both runs are inside suggest before either commits

    def run() -> int:
        start.wait()
        with Session(routing.engine_for(slug)) as db:
            held = consolidation.suggest(db, TODAY).held
            db.commit()
            return held

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = sorted(pool.map(lambda _: run(), range(2)))

    assert results == [0, 3]  # one run held the three lines; the other, once the lock was free, found them held
    assert shop.execute(text("select count(*) from consolidation_proposal")).scalar_one() == 1
    assert len(_held(shop)) == 3
