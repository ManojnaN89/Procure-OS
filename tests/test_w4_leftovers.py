"""Wave 4 leftovers (owner 12 Dec): the cutover knows the segregation-of-duties tables, a price hold is the buyer's and
not in Finance's held invoices, the store's expected deliveries count lateness in working days of the place the goods go
to, and the purchase order list carries the first item's code for the hover.
"""

from datetime import date, timedelta
from typing import Any

from confirmation_support import send_p
from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.orm import Session
from supplier_answer_support import answer
from test_orders import _headers, shop  # noqa: F401 - fixtures
from test_sourcing import Outbox, db, outbox  # noqa: F401 - fixtures

from p2p.formulas import invoice_holds as holds
from p2p.formulas.calendar import BusinessCalendar, pin_today
from p2p.main import app
from p2p.platform import cutover
from p2p.platform.boards import finance
from p2p.platform.ui_api import _days_late

client = TestClient(app)


# ---- cutover ---------------------------------------------------------------------------------------------------------


def test_cutover_carries_the_sod_rules_and_leaves_the_monthly_reviews_in_the_archive() -> None:
    # the rule is versioned company data (like approval_rule); a month marked reviewed is setup history (like the
    # close checks of the setup period)
    assert "sod_rule" in cutover.CARRIED and cutover.CARRIED["sod_rule"] is None
    assert "sod_review" in cutover.NOT_CARRIED and "sod_review" not in cutover.CARRIED
    assert "period_close_check" in cutover.NOT_CARRIED


# ---- a price hold is the buyer's ---------------------------------------------------------------------------------------


def test_a_price_hold_sits_in_the_buyer_queue_and_any_other_hold_with_finance() -> None:
    assert holds.queue_of("blocked", price_hold=True) == "buyer"
    assert holds.queue_of("blocked") == "hold"
    assert holds.queue_of("blocked", waiting_goods=True) == "waiting"
    assert holds.queue_of("approved", price_hold=True) == "other"  # only a blocked invoice is held


def test_finance_held_rows_leave_out_the_buyer_and_the_goods_queues() -> None:
    def invoice(no: str, queue: str) -> dict[str, Any]:
        return {"id": no, "queue": queue, "received_on": None, "block_why": None, "number": no, "supplier": "S",
                "total": "10.00", "reason": "", "msme": False}  # fmt: skip

    env: Any = type("Env", (), {"today": date(2026, 11, 6), "calendar": BusinessCalendar.of()})()
    rows = finance.held_rows(env, [invoice("H", "hold"), invoice("P", "buyer"), invoice("W", "waiting")])

    assert [r["no"] for r in rows] == ["H"]


# ---- expected deliveries count working days ----------------------------------------------------------------------------


def _line(due: date, received: str = "0") -> dict[str, Any]:
    return {"promised_date": due, "need_by": None, "qty": "10", "received_qty": received}


MON_FRI = BusinessCalendar.of({date(2026, 12, 14)})  # closed on Monday 14 Dec


def test_a_line_is_late_by_the_working_days_passed_since_its_date() -> None:
    friday = date(2026, 12, 11)
    assert _days_late(_line(friday), date(2026, 12, 12), MON_FRI) == 0  # Saturday: past its date, no working day yet
    assert _days_late(_line(friday), date(2026, 12, 14), MON_FRI) == 0  # Monday is a holiday
    assert _days_late(_line(friday), date(2026, 12, 15), MON_FRI) == 1  # Tuesday: the first working day after it
    assert _days_late(_line(friday), date(2026, 12, 18), MON_FRI) == 4
    assert _days_late(_line(friday), friday, MON_FRI) == 0  # due today is not late
    assert _days_late(_line(friday, received="10"), date(2026, 12, 18), MON_FRI) == 0  # all received


def _working_days(shop: Session, after: date, upto: date) -> int:
    """An oracle of its own: the place works Monday to Saturday; its closed days straight from the holiday table."""
    closed = {r[0] for r in shop.execute(text("select holiday_date from ref_holiday where kind = 'closed'"))}
    days, day = 0, after
    while day < upto:
        day += timedelta(days=1)
        days += day.weekday() != 6 and day not in closed
    return days


def test_the_store_list_counts_lateness_in_working_days_of_the_place(shop: Session, outbox: Outbox) -> None:  # noqa: F811
    # given scenario P delivered to a Monday-to-Saturday place, line 2 promised for Wednesday 9 Dec, and Friday 11 Dec
    # a closed day there (send_p makes the place's calendar)
    po_no, logins, token = send_p(shop, outbox)
    assert answer(client, outbox.sent, token, {"action": "accept", "date_2": "2026-12-09"}).status_code == 200
    shop.execute(
        text(
            "insert into ref_holiday (holiday_date, name, kind, scope) values ('2026-12-11', 'Closed', 'closed', 'central')"
        )
    )
    shop.commit()

    # when the store opens its expected deliveries on Monday 14 Dec
    today = date(2026, 12, 14)
    pin_today(today)
    (waiting,) = client.get(
        "/api/receiving/waiting", headers=_headers(shop.info["slug"], logins["store"], "Store")
    ).json()

    # then line 1 (due 7 Dec) is five working days late and line 2 (promised 9 Dec) three, not seven and five calendar
    # days; line 3 is due today
    late = {ln["line_no"]: (ln["late"], ln["days_late"]) for ln in waiting["lines"]}
    assert _working_days(shop, date(2026, 12, 7), today) == 5 and _working_days(shop, date(2026, 12, 9), today) == 3
    assert late == {1: (True, 5), 2: (True, 3), 3: (False, 0)}
    assert waiting["id"] == po_no


# ---- the purchase order list --------------------------------------------------------------------------------------------


def test_the_order_list_gives_the_first_item_its_code(shop: Session, outbox: Outbox) -> None:  # noqa: F811
    po_no, logins, _ = send_p(shop, outbox)

    orders = client.get("/api/purchase-orders", headers=_headers(shop.info["slug"], logins["buyer"], "Buyer")).json()

    (order,) = [o for o in orders if o["id"] == po_no]
    code = shop.execute(text("select item_code from po_line where po_no = :n and line_no = 1"), {"n": po_no}).scalar()
    assert order["first_item"]["code"] == code == "A" and order["first_item"]["name"]
