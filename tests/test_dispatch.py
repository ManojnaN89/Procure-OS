"""Sending an approved order to the supplier, and the supplier's acknowledgement."""

from datetime import UTC, date, datetime, timedelta
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.orm import Session
from test_orders import TODAY, D, _headers, _logins, shop  # noqa: F401 - fixtures
from test_sourcing import Outbox, _price, _request, _source, db, outbox  # noqa: F401 - fixtures

from p2p.agents import autonomy
from p2p.main import app
from p2p.orders import dispatch, service, workflow
from p2p.platform import audit, exceptions, sod, tenants, worker
from p2p.platform import outbox as mail_outbox

client = TestClient(app)


def _approved_order(shop: Session, logins: dict[str, int], qty: str = "10") -> str:
    """An order on the contract price of S1 (Maharashtra, GST 18%) approved by the procurement head."""
    _price(shop, "S1", "A", "100")
    request = _request(shop, f"R-{qty}", [("A", qty, None, "C1")])
    _source(shop, request, dispatch=False)
    made = service.order_request(shop, shop.info["slug"], request, as_of=TODAY)
    (po_no,) = made.waiting or made.pos
    if made.waiting:
        workflow.approve(shop, shop.info["slug"], po_no, logins["procurement"])
    return po_no


def _dispatch_email(db: Session, subject: str) -> dict[str, Any]:
    return dict(
        db.execute(text("select * from email_message where direction = 'out' and subject = :s"), {"s": subject})
        .mappings()
        .one()
    )


def test_an_approved_order_is_emailed_to_the_supplier_with_what_it_says(shop: Session, outbox: Outbox) -> None:  # noqa: F811
    logins = _logins(shop)
    po_no = _approved_order(shop, logins)
    outbox.sent.clear()

    to = dispatch.send_po(shop, po_no, sod.user(logins["buyer"]))

    assert to == "s1@supplier.example"
    (mail,) = outbox.sent
    assert mail["subject"] == f"Purchase order {po_no}" and mail["reply_to"].startswith(f"po+{po_no}+")
    body = mail["body"]
    assert "Dear Contact S1," in body and f"Order: {po_no}" in body and "Deliver to: Bengaluru store" in body
    assert "1. Bearing (A) - 10 NOS" in body and "GST 18%" in body
    assert "Order total:" in body and "1,180.00" in body  # 10 x 100 plus 18%
    status, sent_to, sent_at = shop.execute(text("select status, sent_to, sent_at is not null from po")).one()
    assert (status, sent_to, sent_at) == ("sent", "s1@supplier.example", True)
    assert shop.execute(text("select count(*) from audit_event where action = 'po.send'")).scalar_one() == 1
    assert shop.execute(text("select count(*) from email_message where linked_id = :p"), {"p": po_no}).scalar_one() == 1


@pytest.mark.parametrize("status", ["draft", "submitted", "sent", "cancelled"])
def test_only_an_approved_order_can_be_sent(shop: Session, outbox: Outbox, status: str) -> None:  # noqa: F811
    po_no = _approved_order(shop, _logins(shop))
    shop.execute(text("update po set status = :s"), {"s": status})
    shop.commit()
    outbox.sent.clear()

    with pytest.raises(dispatch.DispatchError, match=f"is {status}"):
        dispatch.send_po(shop, po_no)

    assert outbox.sent == []


def test_a_held_order_a_blocked_supplier_or_missing_address_stops_the_send(shop: Session, outbox: Outbox) -> None:  # noqa: F811
    po_no = _approved_order(shop, _logins(shop))
    outbox.sent.clear()
    shop.execute(text("update po set hold_reason = 'Price above the estimate'"))
    shop.commit()
    with pytest.raises(dispatch.DispatchError, match="on hold"):
        dispatch.send_po(shop, po_no)
    shop.execute(text("update po set hold_reason = null"))
    shop.execute(text("update supplier set status = 'blocked' where code = 'S1'"))
    shop.commit()
    with pytest.raises(dispatch.DispatchError, match="is blocked"):
        dispatch.send_po(shop, po_no)
    shop.execute(text("update supplier set status = 'active' where code = 'S1'"))
    shop.execute(text("update supplier_document set verified = false where supplier_code = 'S1' and doc_type = 'pan'"))
    shop.commit()
    with pytest.raises(dispatch.DispatchError, match="PAN card is not verified"):
        dispatch.send_po(shop, po_no)
    shop.execute(text("update supplier_document set verified = true where supplier_code = 'S1'"))
    shop.execute(text("delete from supplier_contact where supplier_code = 'S1'"))
    shop.commit()
    with pytest.raises(dispatch.DispatchError, match="no email address"):
        dispatch.send_po(shop, po_no)

    assert outbox.sent == [] and shop.execute(text("select status from po")).scalar_one() == "approved"


def test_a_failed_po_stays_to_send_until_the_worker_retries_it(shop: Session, outbox: Outbox) -> None:
    po_no = _approved_order(shop, _logins(shop))
    now = datetime(2026, 11, 24, 10, tzinfo=UTC)
    outbox.refuse = {"s1@supplier.example"}

    assert dispatch.send_po(shop, po_no, now=now) == "s1@supplier.example"
    assert shop.execute(text("select status from po")).scalar_one() == "approved" and outbox.sent == []
    queued = _dispatch_email(shop, f"Purchase order {po_no}")
    message_id = queued["message_id"]
    assert (queued["status"], queued["attempts"]) == ("queued", 1)
    assert queued["last_error"] == "The mail server could not be reached."

    outbox.refuse = set()
    assert mail_outbox.deliver(shop, message_id, shop.info["slug"], now=now + timedelta(minutes=14)) == "deferred"
    ctx = worker.JobContext(0, shop.info["slug"], {"message_id": message_id}, now + timedelta(minutes=15))
    mail_outbox._email_job(ctx)
    mail_outbox._email_job(ctx)
    assert shop.execute(text("select status from po")).scalar_one() == "sent"
    assert [m["to"] for m in outbox.sent if m["subject"] == f"Purchase order {po_no}"] == ["s1@supplier.example"]
    assert _dispatch_email(shop, f"Purchase order {po_no}")["attempts"] == 2


def test_three_failed_po_retries_create_one_buyer_exception_and_retry_now_can_clear_it(
    shop: Session, outbox: Outbox
) -> None:
    logins = _logins(shop)
    po_no = _approved_order(shop, logins)
    now = datetime(2026, 11, 24, 10, tzinfo=UTC)
    outbox.refuse = {"s1@supplier.example"}
    dispatch.send_po(shop, po_no, now=now)
    subject = f"Purchase order {po_no}"
    for delay in (timedelta(minutes=15), timedelta(hours=1), timedelta(hours=4)):
        row = _dispatch_email(shop, subject)
        assert row["po_retry_at"] == now + delay
        now += delay
        mail_outbox._email_job(worker.JobContext(0, shop.info["slug"], {"message_id": row["message_id"]}, now))

    row = _dispatch_email(shop, subject)
    assert (row["status"], row["attempts"], row["po_retry_at"]) == ("failed", 4, None)
    task = shop.execute(text("select assignee, status from task where kind = 'email_failed'")).one()
    assert task == (logins["buyer"], "open")
    (case,) = list(exceptions._email_failed(shop))
    assert case.ref == po_no and "could not be reached" in case.reason
    assert shop.execute(text("select count(*) from audit_event where action = 'po.send_attempt_failed'")).scalar() == 4

    outbox.refuse.clear()
    dispatch.send_po(shop, po_no, sod.user(logins["buyer"]), now=now, retry=True)
    assert _dispatch_email(shop, subject)["status"] == "sent"
    assert shop.execute(text("select status from task where kind = 'email_failed'")).scalar() == "done"
    assert (
        shop.execute(text("select count(*) from audit_event where action = 'po.send_attempt_succeeded'")).scalar() == 1
    )


def test_a_fault_after_the_mail_is_queued_and_before_the_commit_leaves_no_mail_and_no_row(
    shop: Session, outbox: Outbox, monkeypatch: pytest.MonkeyPatch
) -> None:  # noqa: F811
    # the outbox (11a.1, DF-23): the mail is kept or dropped with the order's own change, never sent without it
    po_no = _approved_order(shop, _logins(shop))
    record = audit.record

    def fails_on_send(*args: Any, **kw: Any) -> None:
        if args[2] == "po.send_requested":
            raise RuntimeError("the server stopped")
        record(*args, **kw)

    monkeypatch.setattr(audit, "record", fails_on_send)
    with pytest.raises(RuntimeError, match="stopped"):
        dispatch.send_po(shop, po_no)
    monkeypatch.setattr(audit, "record", record)
    shop.rollback()

    assert shop.execute(text("select status from po")).scalar_one() == "approved"
    subject = f"Purchase order {po_no}"
    assert shop.execute(text("select count(*) from email_message where subject = :s"), {"s": subject}).scalar_one() == 0
    worker.run_once(tenant=shop.info["slug"])  # its email job finds no mail to send
    assert [m for m in outbox.sent if m["subject"] == subject] == []


def test_the_supplier_acknowledges_with_a_date_and_a_late_promise_is_flagged(shop: Session, outbox: Outbox) -> None:  # noqa: F811
    logins = _logins(shop)
    po_no = _approved_order(shop, logins)
    dispatch.send_po(shop, po_no)
    with pytest.raises(dispatch.DispatchError, match="does not exist"):
        dispatch.acknowledge(shop, "NOPE", sod.user(1), promised=None, note=None)

    # The line is due on Friday. Monday is the first working day and Thursday is the fourth.
    shop.execute(text("update location set working_days = 'Mon-Fri' where code = 'WH-BLR'"))
    shop.commit()
    with pytest.raises(dispatch.DispatchError, match="26 Nov 2026 is 4 working days after 20 Nov 2026"):
        dispatch.acknowledge(shop, po_no, sod.user(logins["buyer"]), promised={1: date(2026, 11, 26)}, note="x")
    assert shop.execute(text("select status from po")).scalar_one() == "sent"  # nothing written
    warnings = dispatch.acknowledge(
        shop, po_no, sod.user(logins["buyer"]), promised={1: date(2026, 11, 23)}, note="Dispatch Monday"
    )

    assert warnings == ["line 1 (Bearing): 23 Nov 2026, 1 working day later than ordered (20 Nov 2026)"]
    assert shop.execute(text("select status, ack_note, acknowledged_at is not null from po")).one() == (
        "acknowledged",
        "Dispatch Monday",
        True,
    )
    assert shop.execute(text("select promised_date from po_line")).scalar_one() == date(2026, 11, 23)
    with pytest.raises(dispatch.DispatchError, match="only a sent order"):
        dispatch.acknowledge(shop, po_no, sod.user(1), promised=None, note=None)


def test_a_promise_within_the_accepted_slip_is_not_flagged(shop: Session, outbox: Outbox) -> None:  # noqa: F811
    po_no = _approved_order(shop, _logins(shop))
    dispatch.send_po(shop, po_no)

    assert dispatch.acknowledge(shop, po_no, sod.user(1), promised={1: date(2026, 11, 19)}, note=None) == []


def test_an_order_not_acknowledged_in_two_working_days_is_overdue(shop: Session, outbox: Outbox) -> None:  # noqa: F811
    po_no = _approved_order(shop, _logins(shop))
    dispatch.send_po(shop, po_no)
    shop.execute(text("update po_version set sent_at = :t"), {"t": datetime(2026, 11, 6, 10, 0, tzinfo=UTC)})  # Friday
    shop.commit()
    po = dict(shop.execute(text("select * from po")).mappings().one())

    assert dispatch.ack_overdue(shop, po, date(2026, 11, 10)) is False  # Tuesday is the second working day
    assert dispatch.ack_overdue(shop, po, date(2026, 11, 11)) is True
    shop.execute(text("update po_version set sent_at = null"))
    shop.commit()
    assert dispatch.ack_overdue(shop, po, date(2026, 11, 11)) is False  # not mailed: no clock


def _queued_sends(slug: str) -> int:
    with tenants.control_engine().connect() as c:
        return int(
            c.execute(
                text("select count(*) from job where tenant_slug = :t and kind = 'send_po' and status = 'queued'"),
                {"t": slug},
            ).scalar_one()
        )


def test_after_approval_the_page_shows_sending_until_the_worker_sends_the_order(shop: Session, outbox: Outbox) -> None:  # noqa: F811
    logins = _logins(shop)
    slug = shop.info["slug"]
    _approved_order(shop, logins)
    assert _queued_sends(slug) == 0  # nothing is queued: a buyer clicks Send

    shop.execute(text("insert into org_setting (key, value) values ('po_send_requires_confirmation', 'false')"))
    shop.commit()
    _price(shop, "S1", "D", "50")
    request = _request(shop, "R-D", [("D", "4", None, "C2")])
    _source(shop, request, dispatch=False)
    (second,) = service.order_request(shop, slug, request, as_of=TODAY).waiting
    approver = _headers(slug, logins["procurement"], "Approver")
    buyer = _headers(slug, logins["buyer"], "Buyer")
    url = f"/api/purchase-orders/{second}"
    result = client.post(f"{url}/approve", headers=approver, json={})
    assert result.status_code == 200, result.text
    assert result.json()["next"]["message"] == "Sending to supplier"
    assert _queued_sends(slug) == 1
    sending = client.get(url, headers=buyer).json()
    assert sending["sending"] and not sending["can_send"]
    outbox.sent.clear()

    job = worker.JobContext(id=-1, tenant=slug, payload={"po_no": second}, now=datetime.now(UTC))
    autonomy.set_kill_switch(shop, sod.user(1), True, "incident")
    dispatch._auto_send(job)
    assert outbox.sent == []  # the kill switch stops automatic sending
    autonomy.set_kill_switch(shop, sod.user(1), False, "over")
    dispatch._auto_send(job)

    assert (
        len(outbox.sent) == 1
        and shop.execute(text("select status from po where no = :n"), {"n": second}).scalar_one() == "sent"
    )
    sent = client.get(url, headers=buyer).json()
    assert sent["status"] == "sent" and not sent["sending"] and not sent["can_send"]


def test_the_order_page_offers_send_and_acknowledge_to_a_buyer_only_at_the_right_time(
    shop: Session, outbox: Outbox
) -> None:  # noqa: F811
    logins = _logins(shop)
    slug = shop.info["slug"]
    po_no = _approved_order(shop, logins)
    buyer, approver = _headers(slug, logins["buyer"], "Buyer"), _headers(slug, logins["procurement"], "Approver")

    page = client.get(f"/api/purchase-orders/{po_no}", headers=buyer).json()
    assert (page["can_send"], page["can_acknowledge"], page["sent_at"]) == (True, False, None)
    assert client.get(f"/api/purchase-orders/{po_no}", headers=approver).json()["can_send"] is False
    assert client.post(f"/api/purchase-orders/{po_no}/send", headers=approver).status_code == 403
    assert client.post(f"/api/purchase-orders/{po_no}/send").status_code == 401

    sent = client.post(f"/api/purchase-orders/{po_no}/send", headers=buyer)
    assert sent.status_code == 200 and sent.json()["sent_to"] == "s1@supplier.example"
    assert client.post(f"/api/purchase-orders/{po_no}/send", headers=buyer).status_code == 409  # not twice
    page = client.get(f"/api/purchase-orders/{po_no}", headers=buyer).json()
    assert (page["can_send"], page["can_acknowledge"], page["status"]) == (False, True, "sent")

    assert (
        client.post(
            f"/api/purchase-orders/{po_no}/acknowledge", json={"lines": {"1": "not a date"}, "note": "x"}, headers=buyer
        ).status_code
        == 422
    )
    acked = client.post(
        f"/api/purchase-orders/{po_no}/acknowledge", json={"lines": {"1": "2026-11-19"}, "note": "phone"}, headers=buyer
    )
    assert acked.status_code == 200 and acked.json()["warnings"] == []
    page = client.get(f"/api/purchase-orders/{po_no}", headers=buyer).json()
    assert page["status"] == "acknowledged" and page["promised_date"] == "2026-11-19"
    assert page["lines"][0]["promised_date"] == "2026-11-19"
    assert D(page["total"]) == D("1180.00")


def test_the_buyer_sees_the_send_failure_and_can_retry_before_the_worker(shop: Session, outbox: Outbox) -> None:
    logins = _logins(shop)
    po_no = _approved_order(shop, logins)
    headers = _headers(shop.info["slug"], logins["buyer"], "Buyer")
    path = f"/api/purchase-orders/{po_no}"
    outbox.refuse = {"s1@supplier.example"}

    refused = client.post(f"{path}/send", headers=headers)
    assert refused.status_code == 200 and refused.json()["status"] == "approved"
    detail = client.get(path, headers=headers).json()
    assert detail["can_send"] and detail["send_retryable"] and detail["send_error"]

    outbox.refuse.clear()
    sent = client.post(f"{path}/send", headers=headers)
    assert sent.status_code == 200 and sent.json()["status"] == "sent"
    assert sent.json()["send_error"] is None
