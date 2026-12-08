"""A buyer's "Remind" and "Follow up" on an order: the platform emails the supplier, writes the audit row, shows it in the
order's history, and refuses a second one the same day. The menu badges equal what the list tabs show."""

from datetime import date, timedelta

from confirmation_support import audits, send_p
from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.orm import Session
from test_orders import _headers, shop  # noqa: F401 - fixtures
from test_sourcing import Outbox, db, outbox  # noqa: F401 - fixtures

from p2p.formulas.calendar import pin_today
from p2p.main import app

client = TestClient(app)
SENT = date(2026, 11, 26)


def _remind(shop: Session, logins: dict[str, int], po_no: str, kind: str) -> tuple[int, dict[str, str]]:
    buyer = _headers(shop.info["slug"], logins["buyer"], "Buyer")
    reply = client.post(f"/api/purchase-orders/{po_no}/remind", json={"kind": kind}, headers=buyer)
    return reply.status_code, reply.json()


def test_the_buyer_reminds_the_supplier_and_it_is_mailed_audited_and_in_the_history(
    shop: Session,
    outbox: Outbox,  # noqa: F811
) -> None:
    # Given an order sent to a supplier who has not confirmed it
    po_no, logins, _ = send_p(shop, outbox, on=SENT)
    pin_today(date(2026, 12, 8))
    outbox.sent.clear()

    # When the buyer presses Remind
    status, body = _remind(shop, logins, po_no, "order")

    # Then the platform mailed the supplier, wrote the audit row and the order's history names it
    assert status == 200, body
    assert [m["subject"] for m in outbox.sent] == [f"Reminder: please accept purchase order {po_no}"]
    assert outbox.sent[0]["to"] == body["sent_to"]
    assert audits(shop, "po.reminder_sent")[-1]["kind"] == "order"
    buyer = _headers(shop.info["slug"], logins["buyer"], "Buyer")
    detail = client.get(f"/api/purchase-orders/{po_no}", headers=buyer).json()
    assert [(r["kind"], r["to"]) for r in detail["reminders"]] == [("order", body["sent_to"])]
    assert detail["reminders"][0]["by"]
    row = next(r for r in client.get("/api/purchase-orders", headers=buyer).json() if r["id"] == po_no)
    assert row["reminded_at"]


def test_a_second_reminder_the_same_day_is_refused_with_the_reason(
    shop: Session,
    outbox: Outbox,  # noqa: F811
) -> None:
    po_no, logins, _ = send_p(shop, outbox, on=SENT)
    pin_today(date(2026, 12, 8))
    assert _remind(shop, logins, po_no, "order")[0] == 200
    outbox.sent.clear()

    status, body = _remind(shop, logins, po_no, "delivery")

    assert status == 409
    assert "already sent today" in body["detail"]
    assert outbox.sent == []


def test_a_supplier_without_a_contact_email_gives_a_clear_error(
    shop: Session,
    outbox: Outbox,  # noqa: F811
) -> None:
    po_no, logins, _ = send_p(shop, outbox, on=SENT)
    shop.execute(text("update supplier_contact set email = null"))
    shop.commit()
    outbox.sent.clear()

    status, body = _remind(shop, logins, po_no, "order")

    assert status == 409
    assert "no contact email" in body["detail"]
    assert outbox.sent == []


def test_the_buyer_menu_counts_equal_the_list_tabs(
    shop: Session,
    outbox: Outbox,  # noqa: F811
) -> None:
    # Given a sent order and the buyer's lists
    _, logins, _ = send_p(shop, outbox, on=SENT)
    pin_today(date(2026, 12, 20))
    buyer = _headers(shop.info["slug"], logins["buyer"], "Buyer")

    counts = client.get("/api/buyer-menu-counts", headers=buyer).json()

    # Then each badge is the size of the tab the page shows
    requests = client.get("/api/requisitions?buying=true", headers=buyer).json()
    orders = client.get("/api/purchase-orders", headers=buyer).json()
    assert counts["to_source"] == len(
        [r for r in requests if r["workflow_status"] == "approved" and r["stage"] == "sourcing"]
    )
    late = [
        o for o in orders
        if o["status"] in ("sent", "acknowledged", "part_received") and not o["held"]
        and (o["delivery"]["overdue"] or o["delivery"]["delayed"])
    ]  # fmt: skip
    assert counts["late"] == len(late)
    rfqs = client.get("/api/rfqs", headers=buyer).json()
    assert counts["ready_to_award"] == len([r for r in rfqs if r["ready_to_award"]])


def test_a_late_delivery_is_overdue_or_delayed_never_both_and_the_menu_badge_counts_each_order_once(
    shop: Session,
    outbox: Outbox,  # noqa: F811
) -> None:
    # Given a sent order whose supplier promised a date after the date we need it, still ahead of us
    po_no, logins, _ = send_p(shop, outbox, on=SENT)
    need = shop.execute(text("select min(need_by) from po_line where po_no = :n"), {"n": po_no}).scalar_one()
    shop.execute(
        text("update po_line set promised_date = :d where po_no = :n"), {"d": need + timedelta(days=3), "n": po_no}
    )
    shop.commit()
    pin_today(need - timedelta(days=2))
    buyer = _headers(shop.info["slug"], logins["buyer"], "Buyer")

    def delivery() -> dict[str, object]:
        orders = client.get("/api/purchase-orders", headers=buyer).json()
        return next(o for o in orders if o["id"] == po_no)["delivery"]  # type: ignore[no-any-return]

    # When the buyer reads the list, then it is delayed, not overdue, and the badge counts it
    assert (delivery()["overdue"], delivery()["delayed"]) == (False, True)
    assert client.get("/api/buyer-menu-counts", headers=buyer).json()["late"] == 1

    # When the promised date has passed too, then it is overdue only, and the badge still counts it once
    pin_today(need + timedelta(days=4))
    assert (delivery()["overdue"], delivery()["delayed"]) == (True, False)
    assert client.get("/api/buyer-menu-counts", headers=buyer).json()["late"] == 1
