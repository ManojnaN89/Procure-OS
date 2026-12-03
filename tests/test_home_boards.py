"""The role home boards of the Dashboard: their colour rules at the edges, and the figures each board reads.

The business day is pinned to Friday 6 November 2026 (conftest).
"""

from datetime import date, timedelta
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.orm import Session
from test_orders import _headers
from test_sourcing import PASSWORD, db  # noqa: F401 - fixtures

from p2p.formulas import boards as rules
from p2p.formulas.calendar import BusinessCalendar
from p2p.main import app
from p2p.platform import boards, routing, users

D = Decimal
TODAY = date(2026, 11, 6)  # a Friday
CAL = BusinessCalendar.of()
client = TestClient(app)


# ---- the colour rules ---------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("deadline", "tone"),
    [
        (TODAY, "red"),  # the 45th day itself: the last day to pay has come
        (TODAY - timedelta(days=1), "red"),
        (TODAY + timedelta(days=7), "amber"),  # inside the 7 warning days
        (TODAY + timedelta(days=8), ""),
    ],
)
def test_an_msme_invoice_is_red_from_its_legal_limit_and_amber_inside_the_warning_days(
    deadline: date, tone: str
) -> None:
    assert rules.msme_tone(TODAY, deadline, 7) == tone


@pytest.mark.parametrize(
    ("used", "tone"),
    [("899.99", ""), ("900", "amber"), ("1000", "amber"), ("1000.01", "red")],
)
def test_a_budget_is_amber_from_90_up_to_100_percent_and_red_above(used: str, tone: str) -> None:
    assert rules.budget_tone(D(used), D("1000")) == tone
    assert rules.budget_tone(D(used), D("0")) == ""  # no budget, nothing to measure


def test_a_delivery_is_at_risk_when_overdue_or_promised_after_its_need_by() -> None:
    need = TODAY + timedelta(days=10)
    assert rules.delivery_at_risk(
        need + timedelta(days=1), need + timedelta(days=1), need, TODAY
    )  # promised a day late
    assert not rules.delivery_at_risk(need, need, need, TODAY)  # promised on the day it is needed
    assert not rules.delivery_at_risk(TODAY, None, TODAY, TODAY)  # due today is not late yet
    assert rules.delivery_at_risk(TODAY - timedelta(days=1), None, TODAY - timedelta(days=1), TODAY)


def test_a_request_to_buy_is_red_within_three_working_days_and_amber_inside_its_lead_time() -> None:
    wednesday = date(2026, 11, 11)  # three working days after Friday
    thursday = date(2026, 11, 12)
    assert rules.request_tone(wednesday, None, TODAY, CAL) == "red"
    assert rules.request_tone(TODAY, None, TODAY, CAL) == "red"  # needed today
    assert rules.request_tone(thursday, 10, TODAY, CAL) == "amber"  # 6 days away, 10 days' lead time
    assert rules.request_tone(thursday, 6, TODAY, CAL) == ""
    assert rules.request_tone(None, 10, TODAY, CAL) == ""


def test_age_build_and_worst_tones_at_their_edges() -> None:
    assert rules.age_tone(7, 7, 30) == "" and rules.age_tone(8, 7, 30) == "amber"
    assert rules.age_tone(30, 7, 30) == "amber" and rules.age_tone(31, 7, 30) == "red"
    assert rules.build_tone(date(2026, 11, 13), TODAY, CAL) == "red"  # five working days away
    assert rules.build_tone(date(2026, 11, 16), TODAY, CAL) == "amber"  # six
    assert rules.worst("", "amber", "red") == "red" and rules.worst("", "amber") == "amber" and rules.worst() == ""


def test_weeks_start_on_monday_and_the_run_rate_finds_the_day_the_budget_is_passed() -> None:
    assert rules.week_start(TODAY) == date(2026, 11, 2) and rules.week_end(TODAY) == date(2026, 11, 8)
    assert rules.weeks_from(TODAY, 3) == [date(2026, 11, 2), date(2026, 11, 9), date(2026, 11, 16)]
    start = date(2026, 4, 1)
    elapsed = (TODAY - start).days + 1  # 220 days
    assert rules.passes_budget_on(D(elapsed), D(elapsed * 2), start, TODAY) == TODAY + timedelta(days=elapsed + 1)
    assert rules.passes_budget_on(D("10"), D("10"), start, TODAY) == TODAY  # already at the budget
    assert rules.passes_budget_on(D("0"), D("10"), start, TODAY) is None  # nothing spent yet


# ---- the boards on a company --------------------------------------------------------------------------------------


def _person(db: Session, role: str) -> routing.TenantContext:  # noqa: F811
    slug = db.info["slug"]
    uid = users.create_user(slug, f"{role.lower()}{db.info['sfx']}@b.example", PASSWORD, f"A {role}", role)
    return routing.TenantContext(slug, uid, role)


def _figure(board: dict, key: str) -> dict:
    return next(k for k in board["kpis"] if k["key"] == key)


def _invoice(db: Session, no: str, supplier: str, received: date, total: str, status: str = "approved") -> None:  # noqa: F811
    db.execute(
        text(
            "insert into invoice (no, supplier_code, supplier_invoice_no, dedupe_key, invoice_date, fy, received_on, "
            "taxable, total, status, payment_block, booked_at) "
            "values (:n, :s, :n, :n, :d, '2026-27', :d, :t, :t, :st, :b, now())"
        ),
        {
            "n": no,
            "s": supplier,
            "d": received,
            "t": total,
            "st": status,
            "b": "match" if status == "blocked" else "none",
        },
    )


def test_every_board_draws_four_figures_for_an_empty_company_and_an_unknown_board_is_refused(db: Session) -> None:  # noqa: F811
    for role, board in (("Planner", "operations"), ("Buyer", "buyer"), ("Approver", "manager"),
                        ("Finance", "finance"), ("Admin", "admin")):  # fmt: skip
        ctx = _person(db, role)
        drawn = client.get(f"/api/workspace/board/{board}", headers=_headers(ctx.slug, ctx.user_id, role))
        assert drawn.status_code == 200, drawn.text
        body = drawn.json()
        assert body["as_of"] == TODAY.isoformat() and len(body["kpis"]) == 4 and body["headline"]
        assert all(k["href"].startswith("#/") for k in body["kpis"])
        assert all(c["empty"] for c in body["charts"] if c["kind"] != "line"), board  # honest empty states, no figures
    refused = client.get("/api/workspace/board/sales", headers=_headers(ctx.slug, ctx.user_id, "Admin"))
    assert refused.status_code == 404


def test_an_msme_invoice_on_its_45th_day_turns_the_finance_card_red(db: Session) -> None:  # noqa: F811
    # Given a micro supplier with a written 45-day agreement: one invoice accepted 45 days ago, one 40 days ago, and a
    # small supplier's invoice with 15 days still to go (outside the 7 warning days)
    db.execute(
        text(
            "update supplier set msme_category = 'micro', msme_agreement = true, agreed_payment_days = 45 where code = 'S1'"
        )
    )
    db.execute(
        text(
            "update supplier set msme_category = 'small', msme_agreement = true, agreed_payment_days = 45 where code = 'S2'"
        )
    )
    _invoice(db, "PI-LIMIT", "S1", TODAY - timedelta(days=45), "1000.00")
    _invoice(db, "PI-SOON", "S1", TODAY - timedelta(days=40), "500.00")
    _invoice(db, "PI-LATER", "S2", TODAY - timedelta(days=30), "700.00")
    db.commit()

    # When finance opens its board
    board = boards.build(db, _person(db, "Finance"), "finance")

    # Then the card counts the two near the limit and is red; the 45th day is red in the queue, the 40th amber
    msme = _figure(board, "msme")
    assert msme["tone"] == "red" and "2 invoices" in msme["sub"] and "1,500" in msme["value"]
    rows = {r["record"]: r for r in board["queue"]}
    assert rows["PI-LIMIT"]["tone"] == "red" and rows["PI-LIMIT"]["reason"] == "MSME · limit reached"
    assert rows["PI-SOON"]["tone"] == "amber" and rows["PI-SOON"]["reason"] == "MSME · 5 days left"
    assert "PI-LATER" not in rows
    assert board["queue"][0]["record"] == "PI-LIMIT"  # the most urgent first


def test_a_blocked_invoice_turns_red_after_seven_working_days(db: Session) -> None:  # noqa: F811
    _invoice(db, "PI-NEW", "S3", TODAY - timedelta(days=1), "100.00", "blocked")
    db.commit()
    ctx = _person(db, "Finance")
    assert _figure(boards.build(db, ctx, "finance"), "blocked")["tone"] == "amber"
    db.execute(
        text("update invoice set received_on = :d where no = 'PI-NEW'"), {"d": date(2026, 10, 27)}
    )  # 8 working days
    db.commit()
    blocked = _figure(boards.build(db, ctx, "finance"), "blocked")
    assert blocked["tone"] == "red" and blocked["value"].startswith("1 · ")


def _order(db: Session, no: str, *, need_by: date, promised: date | None, sent_days_ago: int = 0) -> None:  # noqa: F811
    db.execute(
        text(
            "insert into po (no, supplier_code, ship_to_location, status, total, sent_at) "
            "values (:n, 'S1', 'WH-BLR', 'acknowledged', 1180, :s)"
        ),
        {"n": no, "s": TODAY - timedelta(days=sent_days_ago)},
    )
    db.execute(
        text(
            "insert into po_line (po_no, line_no, item_code, description, qty, unit_price, gst_rate, taxable, source, "
            "need_by, promised_date) values (:n, 1, 'A', 'Bearing', 10, 100, 18, 1000, 'award', :need, :promised)"
        ),
        {"n": no, "need": need_by, "promised": promised},
    )


def test_a_delivery_promised_after_its_need_by_counts_as_at_risk_for_the_buyer_and_the_manager(db: Session) -> None:  # noqa: F811
    need = TODAY + timedelta(days=20)
    _order(db, "PO-LATE", need_by=need, promised=need + timedelta(days=1))
    _order(db, "PO-ONTIME", need_by=need, promised=need)
    db.commit()

    buyer = boards.build(db, _person(db, "Buyer"), "buyer")
    risk = _figure(buyer, "delivery-risk")
    assert risk["value"] == "1 · ₹ 1,000.00" and risk["tone"] == "amber"  # no build within 10 days: amber, not red
    rows = {r["record"]: r for r in buyer["queue"]}
    assert rows["PO-LATE"]["reason"] == "After need-by" and "PO-ONTIME" not in rows

    manager = boards.build(db, _person(db, "Approver"), "manager")
    assert _figure(manager, "delivery-risk")["value"] == "₹ 1,000.00"


def test_a_sent_order_waits_amber_after_one_working_day_and_red_after_two(db: Session) -> None:  # noqa: F811
    db.execute(
        text(
            "insert into po (no, supplier_code, ship_to_location, status, total, sent_at) values "
            "('PO-SENT', 'S1', 'WH-BLR', 'sent', 1180, :s)"
        ),  # fmt: skip
        {"s": date(2026, 11, 4)},  # Wednesday: two working days before Friday
    )
    db.commit()
    ctx = _person(db, "Buyer")
    assert _figure(boards.build(db, ctx, "buyer"), "orders-not-confirmed")["tone"] == "amber"
    db.execute(text("update po set sent_at = :s where no = 'PO-SENT'"), {"s": date(2026, 11, 3)})
    db.commit()
    assert _figure(boards.build(db, ctx, "buyer"), "orders-not-confirmed")["tone"] == "red"


def test_budgets_at_exactly_90_and_100_percent_are_amber_and_one_above_is_red(db: Session) -> None:  # noqa: F811
    # Given three cost centres with Rs 1,000 each for the year and submitted requests holding 900, 1,000 and 1,001
    db.execute(text("insert into gl_account (code, name) values ('5100', 'Stores')"))
    for code, used in (("CC90", "900"), ("CC100", "1000"), ("CC101", "1001"), ("CC10", "100")):
        db.execute(text("insert into cost_centre (code, name, location_code) values (:c, :c, 'WH-BLR')"), {"c": code})
        db.execute(
            text(
                "insert into budget (cost_centre_code, gl_code, period, amount, version, policy) "
                "values (:c, '5100', '2026-04', 1000, 1, 'warn')"
            ),  # fmt: skip
            {"c": code},
        )
        db.execute(
            text(
                "insert into request (no, ship_to_location, type, channel, status, total_value) "
                "values (:n, 'WH-BLR', 'goods', 'planning', 'submitted', :v)"
            ),  # fmt: skip
            {"n": f"R-{code}", "v": used},
        )
        db.execute(
            text(
                "insert into request_line (request_no, line_no, item_code, qty, uom, est_price, gl_code, cost_centre_code) "
                "values (:n, 1, 'A', 1, 'NOS', :v, '5100', :c)"
            ),  # fmt: skip
            {"n": f"R-{code}", "v": used, "c": code},
        )
    db.commit()

    board = boards.build(db, _person(db, "Approver"), "manager")

    figure = _figure(board, "budgets")
    assert figure["value"] == "3" and figure["tone"] == "red" and figure["sub"] == "CC101 at 100%"
    by_code = {r["holder"]: r["tone"] for r in boards.manager.budgets(boards.common.Env(
        db, _person(db, "Finance"), TODAY, CAL))}  # fmt: skip
    assert by_code == {"CC90": "amber", "CC100": "amber", "CC101": "red", "CC10": ""}
    chart = next(c for c in board["charts"] if c["key"] == "budget")
    assert chart["plan"][-1] == "4000.0000" and D(chart["actual"][-1]) == D("3001.00")


def test_a_production_order_with_no_plan_inside_five_working_days_is_red_and_asks_for_the_mrp(db: Session) -> None:  # noqa: F811
    # Given two production orders the ERP sent and the MRP has not planned: one needed next Friday (five working days),
    # one in three weeks (outside the 14 days watched)
    imported = db.execute(
        text(
            "insert into demand_import (source, files, loaded, already_loaded, rejected) "
            "values ('erp', '[]', 2, 0, 0) returning id"
        )  # fmt: skip
    ).scalar_one()
    for no, need in (("MO-SOON", date(2026, 11, 13)), ("MO-LATER", date(2026, 11, 27))):
        db.execute(
            text(
                "insert into production_order (order_no, product_code, qty, need_by, location_code, import_id) "
                "values (:n, 'A', 1, :d, 'WH-BLR', :i)"
            ),  # fmt: skip
            {"n": no, "d": need, "i": imported},
        )
    db.commit()

    board = boards.build(db, _person(db, "Planner"), "operations")

    risk = _figure(board, "production-risk")
    assert risk["value"] == "1" and risk["tone"] == "red" and "MO-SOON" in risk["sub"]
    (mrp,) = [r for r in board["queue"] if r["action"] == "Run MRP"]
    assert mrp["title"] == "Run and release the Bengaluru MRP" and [x["no"] for x in mrp["links"]] == [
        "MO-SOON",
        "MO-LATER",
    ]
    chart = board["charts"][0]
    assert [b["label"] for b in chart["bars"]] == ["MO-SOON", "MO-LATER"] and chart["bars"][0]["week"] == "2026-11-09"


def test_two_requests_asking_for_the_same_item_are_offered_as_one_rfq(db: Session) -> None:  # noqa: F811
    for no in ("R-ONE", "R-TWO"):
        db.execute(
            text(
                "insert into request (no, ship_to_location, type, channel, status, total_value) "
                "values (:n, 'WH-BLR', 'goods', 'planning', 'submitted', 500)"
            ),  # fmt: skip
            {"n": no},
        )
        db.execute(
            text(
                "insert into request_line (request_no, line_no, item_code, qty, uom, est_price) "
                "values (:n, 1, 'A', 5, 'NOS', 100)"
            ),  # fmt: skip
            {"n": no},
        )
    db.commit()

    recs = boards.build(db, _person(db, "Buyer"), "buyer")["recommendations"]

    (combine,) = [r for r in recs if r["area"] == "Combine"]
    assert combine["figure"] == "1 shared item · ₹ 1,000.00"
    assert combine["why"] == "R-ONE and R-TWO both ask for Bearing. Both wait for approval."
