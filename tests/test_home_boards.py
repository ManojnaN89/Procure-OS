"""The role home boards of the Dashboard: their colour rules at the edges, and the figures each board reads.

The business day is pinned to Friday 6 November 2026 (conftest).
"""

from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.orm import Session
from test_orders import _headers
from test_sourcing import PASSWORD, db  # noqa: F401 - fixtures

from p2p.formulas import boards as rules
from p2p.formulas.calendar import BusinessCalendar
from p2p.main import app
from p2p.platform import boards, proposals, routing, sod, tasks, users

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
    assert rules.budget_tone(D(used), D("1000"), D(90)) == tone
    assert rules.budget_tone(D(used), D("0"), D(90)) == ""  # no budget, nothing to measure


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


def _figure(board: dict[str, Any], key: str) -> dict[str, str]:
    figures: list[dict[str, str]] = board["kpis"]
    return next(k for k in figures if k["key"] == key)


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
        assert (
            body["as_of"] == TODAY.isoformat()
            and len(body["kpis"]) == 4
            and (body["headline"] or board in ("buyer", "finance", "manager"))
        )  # the buyer, finance and manager boards have no sentence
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

    # Then the card to pay turns red and counts the two near the limit; the 45th day is red in the queue, the 40th amber
    pay = _figure(board, "to-pay")
    assert pay["tone"] == "red" and pay["sub"] == "This week · 2 small supplier invoices due within 7 days"
    rows = {r["record"]: r for r in board["queue"]}
    assert rows["PI-LIMIT"]["tone"] == "red" and rows["PI-LIMIT"]["reason"] == "Limit reached"
    assert rows["PI-SOON"]["tone"] == "amber" and rows["PI-SOON"]["reason"] == "5 days left"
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
    assert blocked["tone"] == "red" and blocked["value"] == "1"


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
    assert (
        risk["value"] == "1" and risk["tone"] == "amber"
    )  # the buyer's figure is the count; amber: no build within 10 days
    rows = {r["record"]: r for r in buyer["queue"]}
    assert rows["PO-LATE"]["reason"] == "Delayed delivery" and "PO-ONTIME" not in rows

    ctx = _person(db, "Approver")
    manager = boards.build(db, ctx, "manager")
    assert _figure(manager, "escalated")["value"] == "0"  # one day late is not escalated
    details = client.get(
        "/api/workspace/delivery-risk-lines",
        headers=_headers(ctx.slug, ctx.user_id, ctx.role),
    )
    assert details.status_code == 200, details.text
    (late,) = details.json()
    assert late["record"] == "PO-LATE" and late["value"] == "1000.00"
    assert late["reason"] == "Promised after the need-by date"


def test_a_sent_order_waits_amber_after_one_working_day_and_red_after_two(db: Session) -> None:  # noqa: F811
    db.execute(
        text(
            "insert into po (no, supplier_code, ship_to_location, status, total, sent_at) values "
            "('PO-SENT', 'S1', 'WH-BLR', 'sent', 1180, :s)"
        ),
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
            ),
            {"c": code},
        )
        db.execute(
            text(
                "insert into request (no, ship_to_location, type, channel, status, total_value) "
                "values (:n, 'WH-BLR', 'goods', 'planning', 'submitted', :v)"
            ),
            {"n": f"R-{code}", "v": used},
        )
        db.execute(
            text(
                "insert into request_line (request_no, line_no, item_code, qty, uom, est_price, gl_code, cost_centre_code) "
                "values (:n, 1, 'A', 1, 'NOS', :v, '5100', :c)"
            ),
            {"n": f"R-{code}", "v": used, "c": code},
        )
    db.commit()

    board = boards.build(db, _person(db, "Approver"), "manager")

    figure = _figure(board, "budgets")
    assert figure["value"] == "3" and figure["tone"] == "red" and figure["sub"] == "Highest 100.1% used"
    by_code = {r["holder"]: r["tone"] for r in boards.manager.budgets(boards.common.Env(
        db, _person(db, "Finance"), TODAY, CAL))}  # fmt: skip
    assert by_code == {"CC90": "amber", "CC100": "amber", "CC101": "red", "CC10": ""}


def test_a_production_order_with_no_plan_inside_five_working_days_is_red_and_asks_for_the_mrp(db: Session) -> None:  # noqa: F811
    # Given two production orders the ERP sent and the MRP has not planned: one needed next Friday (five working days),
    # one in three weeks (outside the 14 days watched)
    imported = db.execute(
        text(
            "insert into demand_import (source, files, loaded, already_loaded, rejected) "
            "values ('erp', '[]', 2, 0, 0) returning id"
        )
    ).scalar_one()
    for no, need in (("MO-SOON", date(2026, 11, 13)), ("MO-LATER", date(2026, 11, 27))):
        db.execute(
            text(
                "insert into production_order (order_no, product_code, qty, need_by, location_code, import_id) "
                "values (:n, 'A', 1, :d, 'WH-BLR', :i)"
            ),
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


def _two_requests_for_item_a(db: Session, status: str) -> None:
    for no in ("R-ONE", "R-TWO"):
        db.execute(
            text(
                "insert into request (no, ship_to_location, type, channel, status, total_value) "
                "values (:n, 'WH-BLR', 'goods', 'planning', :s, 500)"
            ),
            {"n": no, "s": status},
        )
        db.execute(
            text(
                "insert into request_line (request_no, line_no, item_code, qty, uom, est_price) "
                "values (:n, 1, 'A', 5, 'NOS', 100)"
            ),
            {"n": no},
        )
    db.commit()


def _combine_cards(db: Session) -> list[dict[str, Any]]:
    recs = boards.build(db, _person(db, "Buyer"), "buyer")["recommendations"]
    return [r for r in recs if r.get("kind") == "combine"]


def test_requests_still_waiting_for_approval_are_not_offered_for_combining(db: Session) -> None:  # noqa: F811
    # Given two requests for the same item that nobody has approved yet
    _two_requests_for_item_a(db, "submitted")

    # When the buyer's recommendations are drawn
    # Then there is no Combine card: a buyer combines what is approved, not what may still change
    assert _combine_cards(db) == []


def test_two_approved_requisitions_for_one_item_are_one_card_with_a_title_a_line_and_links(db: Session) -> None:  # noqa: F811
    # Given two approved requests for the same item, neither sourced
    _two_requests_for_item_a(db, "approved")

    # When the buyer's recommendations are drawn
    (card,) = _combine_cards(db)

    # Then the card says what to combine, in words, and names the requisitions as links
    assert card["area"] == "Combine 2 requisitions"
    assert card["figure"] == "Bearing · ₹ 1,000.00"
    assert [x["no"] for x in card["links"]] == ["R-ONE", "R-TWO"]
    assert [x["href"] for x in card["links"]] == ["#/requisitions/R-ONE", "#/requisitions/R-TWO"]
    assert "shared item" not in card["figure"] + card["why"]
    assert card["how"] in {"rfq", "po", ""}
    assert [(x["request_no"], x["line_no"]) for x in card["lines"]] == [("R-ONE", 1), ("R-TWO", 1)]


def test_a_line_that_already_has_a_buying_decision_leaves_the_combine_card(db: Session) -> None:  # noqa: F811
    # Given the two approved requests, one of whose lines the buyer already sourced
    _two_requests_for_item_a(db, "approved")
    db.execute(
        text(
            "insert into sourcing_decision (request_no, line_no, method, uom, reason, route, decided_on) "
            "values ('R-ONE', 1, 'rfq', 'NOS', 'x', 'rfq', :d)"
        ),
        {"d": TODAY},
    )
    db.commit()

    # Then only one open line is left for the item and nothing is shared
    assert _combine_cards(db) == []


def test_an_rfq_award_and_its_proposal_are_one_decision_at_the_award_value(
    db: Session,
) -> None:  # noqa: F811
    manager, buyer = _person(db, "Approver"), _person(db, "Buyer")
    db.execute(
        text("insert into org_user (code, name, email, active) values ('U-M', 'Anita Shah', :email, true)"),
        {"email": f"approver{db.info['sfx']}@b.example"},
    )
    db.execute(
        text("insert into rfq (no, due_date, status) values ('RFQ-TEST', :today, 'closed')"),
        {"today": TODAY},
    )
    proposal_id = proposals.propose(
        db,
        sod.user(buyer.user_id),
        action="rfq.award_approve",
        summary="Award RFQ-TEST",
        payload={"rfq_no": "RFQ-TEST"},
        required_permission="po.approve",
        value=D("935000.25"),
    )
    db.execute(
        text(
            "insert into award_decision (rfq_no, round, status, proposed_by, approver, value_taxable, "
            "cgst, sgst, igst, value_total, proposal_id) "
            "values ('RFQ-TEST', 1, 'waiting', :buyer, 'U-M', 935000.25, 0, 0, 0, 935000.25, :proposal)"
        ),
        {"buyer": str(buyer.user_id), "proposal": proposal_id},
    )
    db.commit()

    headers = _headers(manager.slug, manager.user_id, "Approver")
    inbox = client.get("/api/approvals", headers=headers).json()
    board = client.get("/api/workspace/board/manager", headers=headers).json()

    # earlier tests in this module leave other work in the same inbox; the award itself must appear once, as one row
    (award,) = [row for row in inbox["rows"] if row["ref"] == "RFQ-TEST"]
    assert award["value"] == "935000.25" and award["type"] == "award"
    (queued,) = [row for row in board["queue"] if row["record"] == "RFQ-TEST"]
    assert D(queued["amount"]) == D("935000.25")
    # the card, the table and the badge are one count
    assert (
        _figure(board, "decisions")["value"]
        == str(inbox["total"])
        == str(client.get("/api/approvals/count", headers=headers).json()["count"])
    )


def test_only_approved_unsourced_lines_open_from_requests_to_buy(db: Session) -> None:  # noqa: F811
    buyer = _person(db, "Buyer")
    db.execute(text("insert into org_user (code, name, active) values ('U-BUY', 'Category Buyer', true)"))
    db.execute(text("update item_category set buyer_user = 'U-BUY' where code = 'C1'"))
    for number, status in (("REQ-READY", "approved"), ("REQ-WAITING", "submitted")):
        db.execute(
            text(
                "insert into request (no, ship_to_location, type, channel, status, total_value) "
                "values (:n, 'WH-BLR', 'goods', 'planning', :s, 525.25)"
            ),
            {"n": number, "s": status},
        )
        db.execute(
            text(
                "insert into request_line (request_no, line_no, item_code, qty, uom, est_price) "
                "values (:n, 1, 'A', 5, 'NOS', 105.05)"
            ),
            {"n": number},
        )
    db.commit()

    headers = _headers(buyer.slug, buyer.user_id, "Buyer")
    (row,) = client.get("/api/workspace/requests-to-buy", headers=headers).json()
    tile = _figure(
        client.get("/api/workspace/board/buyer", headers=headers).json(),
        "requests-to-buy",
    )

    assert row["record"] == "REQ-READY" and row["value"] == "525.25"
    assert row["owner"] == "Category Buyer"
    assert tile["value"] == "1"  # one measure per figure: the count (the value is in the list)
    # the dashboard row names the step as the requisition page names it for the line, not a generic "Source"
    page_step = client.get("/api/requisitions/REQ-READY", headers=headers).json()["page"]["lines"]["1"]["route"]["step"]
    board = client.get("/api/workspace/board/buyer", headers=headers).json()
    (queued,) = [r for r in board["queue"] if r["record"] == "REQ-READY"]
    assert queued["action"] == page_step and page_step in {"Create RFQ", "Create PO", "Ask Manager"}
    db.execute(text("update org_user set active = false where code = 'U-BUY'"))
    db.commit()
    (unassigned,) = client.get("/api/workspace/requests-to-buy", headers=headers).json()
    assert unassigned["owner"] == "Buyer"


def test_a_requisition_with_several_lines_is_one_row_and_one_count_in_the_list_the_card_and_the_menu(
    db: Session,  # noqa: F811
) -> None:
    # Given the buyer, one approved requisition of two lines in one unit and one of two lines in different units
    buyer = _person(db, "Buyer")
    for number, lines in (
        ("REQ-MULTI", (("A", "3", "NOS", "10.00", 12), ("B", "4", "NOS", "25.50", 9))),
        ("REQ-MIXED", (("A", "2", "NOS", "10.00", 20), ("B", "5", "KGS", "30.00", 21))),
    ):
        db.execute(
            text(
                "insert into request (no, ship_to_location, type, channel, status, total_value) "
                "values (:n, 'WH-BLR', 'goods', 'planning', 'approved', 100)"
            ),
            {"n": number},
        )
        for line_no, (item, qty, uom, price, days) in enumerate(lines, 1):
            db.execute(
                text(
                    "insert into request_line (request_no, line_no, item_code, qty, uom, est_price, need_by) "
                    "values (:n, :l, :i, :q, :u, :p, :d)"
                ),
                {
                    "n": number,
                    "l": line_no,
                    "i": item,
                    "q": qty,
                    "u": uom,
                    "p": price,
                    "d": TODAY + timedelta(days=days),
                },
            )
    db.commit()
    headers = _headers(buyer.slug, buyer.user_id, "Buyer")

    # When the buyer reads the list, the dashboard card and the menu badge
    rows = {r["record"]: r for r in client.get("/api/workspace/requests-to-buy", headers=headers).json()}
    board = client.get("/api/workspace/board/buyer", headers=headers).json()
    menu = client.get("/api/buyer-menu-counts", headers=headers).json()

    # Then each requisition is one row, with its items, the total of each unit, and its value
    multi, mixed = rows["REQ-MULTI"], rows["REQ-MIXED"]
    assert multi["item"] == "Bearing and 1 more" and multi["items"] == ["Bearing", "Seal"]
    assert (multi["unit_totals"], multi["value"]) == ([{"uom": "NOS", "qty": "7"}], "132.00")  # 3 x 10.00 + 4 x 25.50
    assert multi["due"] == (TODAY + timedelta(days=9)).isoformat()  # the earliest line
    assert len(mixed["unit_totals"]) == 2  # two units: each has its own total
    assert {multi["action"], mixed["action"]} <= {"Create RFQ", "Create PO", "Ask Manager"}
    # and the card and the badge count requisitions, as the list has rows
    assert _figure(board, "requests-to-buy")["value"] == str(len(rows))
    assert menu["to_source"] == len(rows)
    lines = db.scalar(
        text("select count(*) from request_line l join request r on r.no = l.request_no where r.status = 'approved'")
    )
    assert lines > len(rows)  # more lines than requisitions: it was the requisitions that were counted


def test_an_approved_invoice_is_stuck_only_after_the_due_date_has_aged(
    db: Session,
) -> None:  # noqa: F811
    manager = _person(db, "Approver")
    _invoice(db, "PI-FUTURE", "S1", TODAY - timedelta(days=40), "25.00")
    _invoice(db, "PI-OVERDUE", "S1", TODAY - timedelta(days=40), "50.00")
    db.execute(
        text("update invoice set due_date = :due where no = 'PI-FUTURE'"),
        {"due": TODAY + timedelta(days=2)},
    )
    db.execute(
        text("update invoice set due_date = :due where no = 'PI-OVERDUE'"),
        {"due": TODAY - timedelta(days=14)},
    )
    db.commit()

    headers = _headers(manager.slug, manager.user_id, "Approver")
    (case,) = client.get("/api/control-tower?min_age=8", headers=headers).json()["rows"]

    assert case["id"] == "PI-OVERDUE" and case["since"] == (TODAY - timedelta(days=14)).isoformat()
    assert case["next_step"]


def test_finance_counts_the_invoice_waiting_for_authorisation_and_shows_dates_on_holds(
    db: Session,
) -> None:  # noqa: F811
    finance = _person(db, "Finance")
    _invoice(db, "PI-CHECK", "S1", TODAY, "25.00", "received")
    _invoice(db, "PI-AUTH", "S1", TODAY, "30.00", "awaiting_authorisation")
    _invoice(db, "PI-HOLD", "S1", TODAY, "40.00", "blocked")
    db.commit()

    headers = _headers(finance.slug, finance.user_id, "Finance")
    rows = {r["id"]: r for r in client.get("/api/invoices", headers=headers).json()}
    tile = _figure(client.get("/api/workspace/board/finance", headers=headers).json(), "to-check")

    assert {no for no, row in rows.items() if row["to_check"]} == {
        "PI-CHECK",
        "PI-AUTH",
    }
    assert rows["PI-HOLD"]["due_date"] and tile["value"] == "2"


def test_a_returned_payment_resolves_to_its_run_and_explains_the_bank_code(
    db: Session,
) -> None:  # noqa: F811
    finance = _person(db, "Finance")
    db.execute(
        text("insert into payment_run (no, run_date, proposed_by, status) values ('RUN-TEST', :day, :uid, 'paid')"),
        {"day": TODAY, "uid": str(finance.user_id)},
    )
    db.execute(
        text(
            "insert into payment (no, run_no, supplier_code, amount, status, fail_reason) "
            "values ('PAY-TEST', 'RUN-TEST', 'S1', 100, 'failed', '(R03)')"
        )
    )
    db.commit()

    headers = _headers(finance.slug, finance.user_id, "Finance")
    lookup = client.get("/api/payments/PAY-TEST/run", headers=headers)
    run = client.get("/api/payment-runs/RUN-TEST", headers=headers).json()

    assert lookup.json() == {"run": "RUN-TEST"}
    assert run["payments"][0]["fail_reason"] == "Account could not be located"
    requester = _person(db, "Requester")
    assert (
        client.get(
            "/api/payments/PAY-TEST/run",
            headers=_headers(requester.slug, requester.user_id, "Requester"),
        ).status_code
        == 403
    )


def test_only_recent_imports_with_problems_are_counted_and_listed(db: Session) -> None:  # noqa: F811
    admin = _person(db, "Admin")
    db.execute(
        text(
            "insert into demand_import (source, files, loaded, already_loaded, rejected, imported_at) "
            "values ('erp', '[]', 0, 0, 2, :today), ('erp', '[]', 2, 0, 0, :today), "
            "('erp', '[]', 0, 0, 2, :old)"
        ),
        {"today": TODAY, "old": TODAY - timedelta(days=8)},
    )
    db.commit()

    headers = _headers(admin.slug, admin.user_id, "Admin")
    (row,) = client.get("/api/workspace/imports-needing-attention", headers=headers).json()
    tile = _figure(client.get("/api/workspace/board/admin", headers=headers).json(), "imports")

    assert row["reason"] == "2 rows left out" and tile["value"] == "1"


@pytest.mark.parametrize("kind", ["replenishment", "mailbox_poll", "None"])
def test_the_admin_board_loads_and_names_a_failed_background_job(db: Session, kind: str) -> None:  # noqa: F811
    admin = _person(db, "Admin")
    tasks.create_task(
        db, admin.slug, kind="job_failed", title=f"A background job failed: {kind}", assignee=admin.user_id,
        sla_hours=8, payload={"job_id": None, "kind": kind, "attempts": 5, "last_error": "boom", "failures": 1},
        now=datetime(2026, 11, 6, 9, 0, tzinfo=UTC),
    )  # fmt: skip
    db.commit()

    drawn = client.get("/api/workspace/board/admin", headers=_headers(admin.slug, admin.user_id, "Admin"))

    assert drawn.status_code == 200, drawn.text
    board = drawn.json()
    tile = _figure(board, "jobs")
    assert tile["value"] == "1" and tile["sub"] and tile["sub"] != "email, timers, mailbox and ERP sync ran"
    assert kind != "replenishment" or tile["sub"] == "Daily restock"  # named after the job, as the case screen is
    assert any(row["reason"] == "Background job" and row["title"] for row in board["queue"])


@pytest.mark.parametrize("touchless", [True, False])
def test_an_issued_autopilot_order_without_a_decision_log_still_counts_once(
    db: Session,
    touchless: bool,
) -> None:  # noqa: F811
    buyer = _person(db, "Buyer")
    _order(db, "PO-AUTO", need_by=TODAY, promised=None)
    _order(db, "PO-HUMAN", need_by=TODAY, promised=None)
    if touchless:
        db.execute(text("update po set touchless = true where no = 'PO-AUTO'"))
    else:
        db.execute(
            text(
                "insert into po_approved_version (po_no, version, approved_by, total, snapshot) "
                "select no, version, 'service:autopilot', total, '{}'::jsonb from po where no = 'PO-AUTO'"
            )
        )
        db.execute(text("update po set approved_version = version where no = 'PO-AUTO'"))
    db.execute(text("update po set touchless = true where no = 'PO-HUMAN'"))
    db.execute(
        text(
            "insert into po_approval_step (po_no, round, step, role, approver, status, acted_by) "
            "select no, approval_round, 1, 'Approver', 'U-M', 'approved', 'U-M' from po where no = 'PO-HUMAN'"
        )
    )
    db.commit()

    headers = _headers(buyer.slug, buyer.user_id, "Buyer")
    data = client.get("/api/autopilot/activity?period=month", headers=headers).json()

    assert data["summary"]["done"] == 1
    assert data["strip"]["by_autopilot"] == 1
    assert data["done"][0]["record"]["ref"] == "PO-AUTO"
