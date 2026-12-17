"""Wave-4 review fixes (12 Dec): the supplier selection names a figure once, the Autopilot limit is judged on the
added-up value of a split purchase, delivery lateness counts the working days of the place the goods go to, and the
monthly review opens on a month with something on it."""

from dataclasses import replace
from datetime import date, timedelta
from decimal import Decimal

import pytest
from confirmation_support import send_p
from sqlalchemy import text
from sqlalchemy.orm import Session
from test_autopilot_po_release import _draft
from test_autopilot_policy import TODAY as AP_TODAY
from test_orders import shop  # noqa: F401 - fixture
from test_small_decisions import _rules
from test_sourcing import Outbox, db, outbox  # noqa: F401 - fixtures
from test_w4_integration import _second_draft

from p2p.formulas import selection as sel
from p2p.formulas.calendar import BusinessCalendar
from p2p.formulas.selection_explain import QuoteFacts, explain
from p2p.orders import autopilot_release
from p2p.platform import alerts, reference, routing, sod_review
from p2p.platform.boards import manager, supply
from p2p.platform.boards.common import Env

# ---- 6. the supplier selection explanation shows a figure once ---------------------------------------------------------

ON = date(2026, 11, 6)
RULE = sel.SelectionRule(3, "weighted", sel.Weights(Decimal(10), Decimal(40), Decimal(40), Decimal(10)), (), True)


def _offer(code: str, cost: str, score: str, parts: dict[str, Decimal], **facts: str) -> QuoteFacts:
    candidate = replace(sel.Candidate(code, Decimal(cost), 4, Decimal("88.1")), score=Decimal(score))
    return QuoteFacts(
        candidate, f"Vendor {code}", f"Q-{code}", Decimal("18.00"),
        Decimal(cost) + Decimal("18.00"), Decimal(cost), "Net 30", 30, "active", rank=1, parts=parts, **facts,  # type: ignore[arg-type]
    )  # fmt: skip


def test_the_on_time_figure_of_a_stronger_delivery_history_is_shown_once() -> None:
    # Given a weighted winner whose delivery history (97% on time) is what puts it ahead
    a = _offer("A", "110.00", "94.0", {"delivery": Decimal("1")}, on_time="97", accepted="99.5")
    b = replace(_offer("B", "100.00", "85.0", {"delivery": Decimal("0.6")}), rank=2)
    # When the recommendation is explained
    got = explain(
        [a, b], RULE, as_of=ON, need_by=ON + timedelta(days=5), input_credit=True, recommended=["A"], decision=""
    )
    # Then "97% on time" is in the reasons once, with the receipt record, and the factor is named without it
    assert sum("97% on time" in reason for reason in got["reasons"]) == 1
    assert "97% on time across recorded receipts" in got["reasons"]
    assert "Stronger delivery history" in got["reasons"]


# ---- 4. the Autopilot limit on the added-up value of a split purchase --------------------------------------------------


def test_two_orders_each_within_the_autopilot_limit_but_over_it_together_go_to_approval(
    shop: Session,  # noqa: F811
    outbox: Outbox,  # noqa: F811
) -> None:
    # Given the split rule (7 days), one wide PO-01 band up to Rs 1,50,000 (so no band is crossed), Autopilot's limit of
    # Rs 50,000, and an Autopilot order of Rs 50,000 to S1 for item A drafted today
    _rules(shop)
    shop.execute(
        text(
            "update approval_rule set min_value = case rule_code when 'PO-01' then 0 when 'PO-02' then 150000.01 "
            "else 500000.01 end, max_value = case rule_code when 'PO-01' then 150000 when 'PO-02' then 500000 "
            "else 999999999 end where document = 'po'"
        )
    )
    shop.commit()
    first = _draft(shop, number="PR-AP-6")
    shop.execute(
        text("update po set created_at = cast(:d as timestamptz) where no = :n"),
        {"d": f"{AP_TODAY} 09:00+05:30", "n": first},
    )
    shop.commit()
    assert autopilot_release.find(shop, first, 1)["state"] == "held"  # type: ignore[index]

    # When Autopilot drafts a second Rs 50,000 order of the same item from the same supplier the same day
    second = _second_draft(shop, "PR-AP-8")

    # Then, added up (Rs 1,00,000), it is over the limit: not held for release, submitted to its approvers
    release = autopilot_release.find(shop, second, 1)
    assert release is not None and release["state"] == "awaiting_approval"
    status = shop.execute(text("select status from po where no = :n"), {"n": second}).scalar()
    assert status == "submitted"
    # and the audit row of the decision says which value the limit was checked against
    (after,) = (
        shop.execute(
            text("select after from audit_event where action = 'autopilot.po_prepare' and entity_id = :n"),
            {"n": second},
        )
        .scalars()
        .all()
    )
    assert after["state"] == "awaiting_approval"
    assert after["limit"]["orders"] == [first]
    assert (Decimal(after["limit"]["value"]), Decimal(after["limit"]["own"])) == (Decimal("100000"), Decimal("50000"))
    # no band was crossed, so it is the limit, not the split band check, that stopped it
    assert not shop.execute(
        text(
            "select 1 from audit_event where action = 'po.split_check' and entity_id = :n and after->>'released' = 'false'"
        ),
        {"n": second},
    ).first()


# ---- 5. delivery lateness in working days of the place the goods go to ------------------------------------------------


def _place_works_saturdays(shop: Session, po_no: str, days: str = "Mon-Sat") -> None:
    shop.execute(
        text("update location set working_days = :d where code = (select ship_to_location from po where no = :n)"),
        {"n": po_no, "d": days},
    )
    shop.commit()


def test_the_late_delivery_alert_counts_the_working_days_of_the_place(shop: Session, outbox: Outbox) -> None:  # noqa: F811
    # Given an order sent, never acknowledged, its lines needed by Mon 7 Dec, going to a plant that works Saturdays
    po_no, _, _ = send_p(shop, outbox)
    _place_works_saturdays(shop, po_no)
    today = date(2026, 12, 14)  # Monday: 7 calendar days, 6 working days at a Monday-to-Saturday plant

    # When the alerts are worked out
    (found,) = alerts.late_deliveries(alerts.Context(shop, today, reference.calendar_for(shop)))

    # Then the title counts the plant's working days, not the calendar days nor the company's default week
    assert found.title == f"Goods on {po_no} are 6 working days late"
    assert found.severity == "medium"


def test_a_date_passed_with_no_working_day_since_says_so_in_the_alert(shop: Session, outbox: Outbox) -> None:  # noqa: F811
    # Given an order whose lines were needed by Friday 11 Dec, at a plant closed on Saturdays
    po_no, _, _ = send_p(shop, outbox)
    _place_works_saturdays(shop, po_no, "Mon-Fri")  # the shop's place may have been given Saturdays by an earlier test
    shop.execute(text("update po_line set need_by = '2026-12-11', promised_date = null where po_no = :n"), {"n": po_no})
    shop.commit()

    # When the alerts are worked out on Saturday
    (found,) = alerts.late_deliveries(alerts.Context(shop, date(2026, 12, 12), reference.calendar_for(shop)))

    # Then it is flagged (the overdue flag stays) and says the date has passed, not "0 days late"
    assert found.title == f"Goods on {po_no}: due date passed"
    assert "0" not in found.title.replace(po_no, "")


MANAGER_TODAY = date(2026, 11, 9)  # a Monday


def _line(no: str, due: date) -> dict[str, object]:
    return {
        "po_no": no, "line_no": 1, "item_code": "BRG", "description": "Bearing", "supplier": "Deccan", "owner": "Neha",
        "ship_to_location": "CHAKAN", "value": Decimal("1000.50"), "due": due, "promised_date": due, "need_by": due,
        "build_need_by": None,
    }  # fmt: skip


def test_the_managers_escalated_deliveries_count_the_working_days_of_the_place(monkeypatch: pytest.MonkeyPatch) -> None:
    # Given a line due Thu 5 Nov at CHAKAN, a plant that works Saturdays, on a board whose company week is Monday-Friday
    env = Env(Session(), routing.TenantContext("test", 1, "Manager"), MANAGER_TODAY, BusinessCalendar.of())
    monkeypatch.setattr(
        reference, "calendar_for_location", lambda _db, place: BusinessCalendar.of(saturday_working=place == "CHAKAN")
    )
    monkeypatch.setattr(supply, "visible_risks", supply.at_risk)  # every line is the Manager's to see
    line = _line("PO-LATE", date(2026, 11, 5))

    # When the Manager's board counts how late it is
    late = manager.days_late(env, line)
    escalated = manager.escalated_lines(env, [line])

    # Then Fri, Sat and Mon count (3 working days at the plant, 2 on the company's week): escalated at 3
    assert late == 3
    assert escalated == [line]
    assert manager.days_late(env, _line("PO-SOON", date(2026, 11, 12))) == 0


# ---- 1. the monthly review opens on a month with something on it -----------------------------------------------------


def test_the_monthly_review_opens_on_the_closed_month_when_it_has_entries_else_on_this_month(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Given the lists of the months, empty until something is put on one
    listed: dict[str, int] = {}

    def review(_db: Session, month: str, scope: str = "reviewers") -> dict[str, object]:
        return {"counts": {"exceptions": listed.get(month, 0), "small_decisions": 0, "runs_signed_alone": 0}}

    monkeypatch.setattr(sod_review, "review", review)
    db = Session()
    # When the page opens mid-December with nothing in November, it is December so far
    assert sod_review.default_month(db, "reviewers", date(2026, 12, 12)) == "2026-12"
    # Then once November has one entry, November (the last month that is over) is the one
    listed["2026-11"] = 1
    assert sod_review.default_month(db, "reviewers", date(2026, 12, 12)) == "2026-11"
    # and in January the month that is over is last December
    listed["2026-12"] = 2
    assert sod_review.default_month(db, "manager", date(2027, 1, 4)) == "2026-12"
