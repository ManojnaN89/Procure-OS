"""Open task and inbox notice scenarios for work that has already moved on."""

from datetime import UTC, datetime, timedelta
from smtplib import SMTPRecipientsRefused
from unittest.mock import MagicMock

import pytest
from sqlalchemy import text
from sqlalchemy.orm import Session
from test_dispatch import _approved_order
from test_orders import _logins, shop  # noqa: F401 - fixture
from test_sourcing import db  # noqa: F401 - fixture

from p2p.orders import short_award
from p2p.orders.po_dispatch_mail import retry_at
from p2p.platform import mail, notifications, task_lifecycle, tasks, worker
from p2p.platform.sod import user

NOW = datetime(2026, 12, 4, 10, tzinfo=UTC)


def _task(db: Session, kind: str, **payload: object) -> int:
    return tasks.create_task(
        db,
        db.info["slug"],
        kind=kind,
        title="Review this work",
        assignee=1,
        sla_hours=8,
        payload=payload,
        now=NOW,
        email=False,
    )


def _assert_closed(db: Session, task_id: int, words: str) -> None:
    assert db.execute(text("select status from task where id = :id"), {"id": task_id}).scalar_one() == "done"
    found = db.execute(
        text("select reason from audit_event where action = 'task.complete' and entity_id = :id"),
        {"id": str(task_id)},
    ).scalar_one()
    assert words in found


@pytest.mark.parametrize(("status", "kind"), [("awarded", "rfq_award"), ("sent", "award_approval")])
def test_the_daily_worker_closes_awarded_or_reopened_rfq_tasks(
    db: Session, status: str, kind: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    db.execute(
        text("insert into rfq (no, due_date, status) values ('RFQ-DONE', :day, :status)"),
        {"day": NOW.date(), "status": status},
    )
    db.execute(
        text("insert into rfq (no, due_date, status) values ('RFQ-WAIT', :day, 'award_proposed')"), {"day": NOW.date()}
    )
    finished = _task(db, kind, rfq_no="RFQ-DONE")
    current = _task(db, "award_approval", rfq_no="RFQ-WAIT")
    monkeypatch.setattr(worker, "enqueue_unique", lambda *args, **kwargs: None)

    task_lifecycle._daily(worker.JobContext(1, db.info["slug"], {}, NOW))

    _assert_closed(db, finished, "award")
    assert db.execute(text("select status from task where id = :id"), {"id": current}).scalar_one() == "open"


def test_reopening_a_quotation_immediately_closes_its_old_award_task(db: Session) -> None:
    db.execute(
        text("insert into rfq (no, due_date, status) values ('RFQ-REOPEN', :day, 'award_proposed')"),
        {"day": NOW.date()},
    )
    task_id = _task(db, "rfq_award", rfq_no="RFQ-REOPEN")

    short_award.reopen(db, "RFQ-REOPEN")

    _assert_closed(db, task_id, "reopened for a new award")


def test_a_po_short_close_task_ends_when_the_po_has_closed(shop: Session) -> None:
    po = _approved_order(shop, _logins(shop))
    task_id = _task(shop, "po_short_close", po_no=po)
    shop.execute(text("update po set status = 'closed' where no = :no"), {"no": po})

    assert task_lifecycle.reconcile(shop, now=NOW) == 1
    assert task_lifecycle.reconcile(shop, now=NOW) == 0
    _assert_closed(shop, task_id, "order balance")


def test_a_superseded_plan_signal_closes_and_the_current_run_signal_stays_open(db: Session) -> None:
    db.execute(text("insert into mrp_run (no, status) values ('MRP-OLD', 'superseded'), ('MRP-NEW', 'done')"))
    old = _task(db, "planning_signal", run_no="MRP-OLD")
    current = _task(db, "planning_signal", run_no="MRP-NEW")

    assert task_lifecycle.reconcile(db, now=NOW) == 1
    _assert_closed(db, old, "newer planning run")
    assert db.execute(text("select status from task where id = :id"), {"id": current}).scalar_one() == "open"


def test_a_person_finishing_the_step_clears_the_autopilot_stop_and_its_notice(db: Session) -> None:
    db.execute(text("insert into rfq (no, due_date, status) values ('RFQ-SENT', :day, 'sent')"), {"day": NOW.date()})
    task_id = _task(db, "autopilot_stop", subject={"type": "rfq", "ref": "RFQ-SENT"}, action="rfq.send")
    notice = notifications.notify(
        db, db.info["slug"], 1, "autopilot_stop", "Autopilot paused", task_id=task_id, email=False
    )

    assert task_lifecycle.reconcile(db, user(1), subject_type="rfq", ref="RFQ-SENT", now=NOW) == 1
    _assert_closed(db, task_id, "work Autopilot stopped on")
    assert db.execute(text("select resolved from notification where id = :id"), {"id": notice}).scalar_one()


def test_a_bill_authorisation_task_closes_after_the_invoice_moves_to_approval(db: Session) -> None:
    db.execute(
        text("""
            insert into invoice (no, supplier_code, supplier_invoice_no, dedupe_key, invoice_date, fy, received_on,
                                 taxable, total, status, payment_block)
            values ('PI-DONE', 'S1', 'BILL1', 'BILL1', :day, '2026-27', :day, 10, 10, 'awaiting_approval', 'none')
        """),
        {"day": NOW.date()},
    )
    task_id = _task(db, "invoice_authorise", invoice_no="PI-DONE")

    assert task_lifecycle.reconcile(db, now=NOW) == 1
    _assert_closed(db, task_id, "past authorisation")


def test_a_recipient_can_dismiss_an_informational_notice_once_with_an_audit_row(db: Session) -> None:
    notice = notifications.notify(db, db.info["slug"], 1, "autopilot_progress", "Order sent", email=False)

    assert not notifications.dismiss(db, 2, notice)
    assert notifications.dismiss(db, 1, notice)
    assert notifications.dismiss(db, 1, notice)
    row = db.execute(
        text("select actor_id, reason from audit_event where action = 'notification.resolve' and entity_id = :id"),
        {"id": str(notice)},
    ).one()
    assert row == ("1", "Dismissed from the inbox.")


def test_po_retry_timing_stops_after_three_retries_or_uncertain_delivery() -> None:
    assert [retry_at(NOW, attempt) for attempt in range(1, 5)] == [
        NOW + timedelta(minutes=15),
        NOW + timedelta(hours=1),
        NOW + timedelta(hours=4),
        None,
    ]
    assert retry_at(NOW, 1, uncertain=True) is None


def test_po_mail_can_retry_a_refused_recipient_but_cannot_assume_delivery_after_a_disconnect(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    smtp = MagicMock()
    connection = smtp.return_value.__enter__.return_value
    monkeypatch.setattr(mail.smtplib, "SMTP", smtp)
    connection.send_message.side_effect = SMTPRecipientsRefused({"supplier@example.test": (550, b"No mailbox")})

    with pytest.raises(SMTPRecipientsRefused) as refused:
        mail.send_email("supplier@example.test", "Purchase order", "Order details")
    assert "supplier's email address" in mail.failure_reason(refused.value)

    connection.send_message.side_effect = mail.smtplib.SMTPServerDisconnected()
    with pytest.raises(mail.DeliveryUncertain):
        mail.send_email("supplier@example.test", "Purchase order", "Order details")
