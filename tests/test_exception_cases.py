"""Every stuck item is a case: an owner, a deadline, escalation, reassignment and a re-check before it closes (block 11,
5.1-5.5). A second sweep writes nothing; the engine, not a person, says when it is resolved.
"""

import uuid
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.orm import Session
from test_invoices import _goods, _invoice, ledger  # noqa: F401 - fixtures
from test_orders import _headers, shop  # noqa: F401 - fixtures
from test_receiving import _receive, store  # noqa: F401 - fixtures
from test_sourcing import PASSWORD, Outbox, db, outbox  # noqa: F401 - fixtures

from p2p.formulas.calendar import IST, business_now, pin_today
from p2p.invoices import service as invoices
from p2p.main import app
from p2p.platform import (
    exception_cases,
    proposals,
    routing,
    tasks,
    tenants,
    users,
    worker,
)

TODAY = date(2026, 11, 6)
D = Decimal
NOW = datetime.now(UTC)


def _person(world: Session, role: str, name: str) -> int:
    return users.create_user(
        world.info["slug"],
        f"{role.lower()}{world.info['sfx']}@x.example",
        PASSWORD,
        name,
        role,
    )


def _ap(world: Session) -> int:
    """An AP login that is a person in the organisation (U11), so a case assigned to them has a manager chain."""
    sfx = world.info["sfx"]
    world.execute(
        text(
            "insert into org_user (code, name, designation, department_code, manager_code, email, active) "
            "values ('U11', 'Ap Asha', 'AP Executive', 'FIN', 'U2', :e, true) on conflict (code) do nothing"
        ),
        {"e": f"ap{sfx}@x.example"},
    )
    world.commit()
    return users.create_user(world.info["slug"], f"ap{sfx}@x.example", PASSWORD, "Ap Asha", "AP")


def _ap2(world: Session) -> int:
    sfx = world.info["sfx"]
    world.execute(
        text(
            "insert into org_user (code, name, designation, department_code, manager_code, email, active) "
            "values ('U12', 'Ap Second', 'AP Executive', 'FIN', 'U2', :e, true) on conflict (code) do nothing"
        ),
        {"e": f"ap2{sfx}@x.example"},
    )
    world.commit()
    return users.create_user(world.info["slug"], f"ap2{sfx}@x.example", PASSWORD, "Ap Second", "AP")


def _admin(world: Session) -> int:
    return _person(world, "Admin", "Admin One")


def _cases(world: Session) -> list[dict]:
    world.expire_all()
    return [
        dict(r)
        for r in world.execute(
            text(
                "select id, kind, case_key, title, assignee, step, due_at, status, resolution "
                "from task where case_key is not null order by id"
            )
        ).mappings()
    ]


def _case_for(world: Session, key: str) -> dict:
    return next(c for c in _cases(world) if c["case_key"] == key)


def test_given_a_price_block_a_held_lot_a_failed_mail_and_a_failed_job_when_the_sweep_runs_then_each_has_one_case(
    ledger: Session, outbox: Outbox
) -> None:  # noqa: F811
    po_no, logins = _goods(ledger, qty="10", price="1000")
    _admin(ledger)
    ap = _ap(ledger)
    held = _invoice(ledger, po_no, "10", "1060", number="SW-1", user=ap)
    ledger.execute(
        text(
            "insert into stock_hold (item_code, location_code, quality, qty, left_qty, reason, source, held_by) "
            "values ('A', 'WH-BLR', 'quarantine', 20, 20, 'seals', 'manual', 'U3')"
        )
    )
    tasks.create_task(
        ledger, ledger.info["slug"], kind="email_failed", title="An email could not be sent to a@supplier.example",
        assignee=ap, sla_hours=8, payload={"linked_type": "po", "ref": "NO-SUCH-PO"}, now=NOW,
    )  # fmt: skip
    with tenants.control_engine().begin() as c:
        job = c.execute(
            text(
                "insert into job (tenant_slug, kind, payload, status, attempts, run_at, last_error) "
                "values (:t, 'raise_test', '{}', 'failed', 5, :n, 'RuntimeError: boom') returning id"
            ),
            {"t": ledger.info["slug"], "n": NOW},
        ).scalar_one()
    exception_cases.open_job_failure(ledger.info["slug"], int(job), "raise_test", 5, "RuntimeError: boom", NOW)

    first = exception_cases.sweep(ledger, ledger.info["slug"], NOW)

    cases = _cases(ledger)
    assert first["created"] >= 2, (
        cases
    )  # the invoice and the held lot; the mail and the job tasks were already the cases
    assert _case_for(ledger, f"invoice:{held.no}")["assignee"] == ap  # the invoice's enterer
    assert any(c["case_key"].startswith("held_stock:") for c in cases)
    assert any(c["kind"] == "email_failed" for c in cases)
    assert any(c["kind"] == "job_failed" for c in cases)
    for c in cases:
        if (
            c["kind"] == "invoice_hold"
        ):  # a held invoice is its own task for the person who can fix it, routed at the hold
            assert c["status"] == "open" and c["due_at"] > NOW, c
            continue
        assert c["status"] == "open" and c["step"] and c["due_at"] > NOW, c

    second = exception_cases.sweep(ledger, ledger.info["slug"], NOW + timedelta(minutes=1))

    assert (second["created"], second["moved"], second["resolved"]) == (0, 0, 0)
    assert len(_cases(ledger)) == len(cases)  # one case per key


def test_the_default_sweep_opens_a_case_on_the_pinned_business_day(ledger: Session, outbox: Outbox) -> None:  # noqa: F811
    po_no, _ = _goods(ledger, qty="10", price="1000")
    ap = _ap(ledger)
    held = _invoice(ledger, po_no, "10", "1060", number="SW-PIN", user=ap)
    pin_today(TODAY)
    try:
        assert business_now() == datetime(2026, 11, 6, 9, tzinfo=IST)
        exception_cases.sweep(ledger, ledger.info["slug"])
    finally:
        pin_today(None)

    case = _case_for(ledger, f"invoice:{held.no}")
    assert case["due_at"].astimezone(IST).date() == date(2026, 11, 9)
    opened = ledger.execute(text("select created_at from task where id = :i"), {"i": case["id"]}).scalar_one()
    assert opened.astimezone(IST).date() == TODAY


def test_when_the_next_step_changes_the_case_moves_and_its_deadline_restarts(ledger: Session, outbox: Outbox) -> None:  # noqa: F811
    po_no, logins = _goods(ledger, qty="10", price="1000")
    ap = _ap(ledger)
    held = _invoice(ledger, po_no, "10", "1060", number="SW-2", user=ap)
    at = datetime(
        2026, 11, 6, 9, 0, tzinfo=UTC
    )  # a fixed morning: after business hours both sweeps roll to the same day
    exception_cases.sweep(ledger, ledger.info["slug"], at)
    before = _case_for(ledger, f"invoice:{held.no}")

    invoices.request_release(ledger, held.no, "Supplier agreed in writing", ap)
    moved = exception_cases.sweep(ledger, ledger.info["slug"], at + timedelta(hours=1))

    after = _case_for(ledger, f"invoice:{held.no}")
    assert moved["moved"] == 1
    assert after["assignee"] != before["assignee"] and "Procure Vikram" in after["step"]
    assert after["due_at"] > before["due_at"]


def test_a_case_no_longer_stuck_is_resolved_by_the_next_sweep(ledger: Session, outbox: Outbox) -> None:  # noqa: F811
    po_no, logins = _goods(ledger, qty="10", price="1000")
    ap = _ap(ledger)
    held = _invoice(ledger, po_no, "10", "1060", number="SW-3", user=ap)
    exception_cases.sweep(ledger, ledger.info["slug"], NOW)
    pid = invoices.request_release(ledger, held.no, "Supplier agreed in writing", ap)
    proposals.approve(ledger, pid, logins["procurement"])

    done = exception_cases.sweep(ledger, ledger.info["slug"], NOW + timedelta(hours=2))

    assert done["resolved"] >= 1
    case = _case_for(ledger, f"invoice:{held.no}")
    assert (case["status"], case["resolution"]) == ("done", "resolved")


def test_a_row_nobody_may_act_on_is_reported_and_does_not_fail_the_sweep(ledger: Session, outbox: Outbox) -> None:  # noqa: F811
    """A ₹0.00 TDS row on the statutory 194Q default waits for the tax owner; with nobody holding tds.confirm the
    sweep leaves it for a person and reports it, instead of failing every other case."""
    po_no, logins = _goods(ledger, qty="10", price="1000")
    ap = _ap(ledger)
    held = _invoice(ledger, po_no, "10", "1060", number="SW-9", user=ap)  # blocked: a case of its own
    other, _ = _goods(ledger, qty="12", price="1000", cat="C2", logins=logins)
    _invoice(ledger, other, "12", "1000", number="SW-9B")  # approved: its ₹0.00 194Q row waits for the tax owner
    (section, amount, tds_invoice) = ledger.execute(
        text("select section_code, amount, invoice_no from tds_entry where status = 'proposed'")
    ).one()
    assert (section, amount) == ("194Q", D("0.00"))

    done = exception_cases.sweep(ledger, ledger.info["slug"], NOW + timedelta(days=10))

    key = f"tds_to_confirm:{tds_invoice}"
    assert done["skipped"] >= 1
    assert _case_for(ledger, f"invoice:{held.no}")["status"] in ("open", "overdue")  # the other cases were made
    # the row nobody may act on is named: no case, and an audit row for that one row
    assert ledger.execute(text("select count(*) from task where case_key = :k"), {"k": key}).scalar_one() == 0
    audit_row = ledger.execute(
        text(
            "select after -> 'reason' from audit_event where action = 'exception.no_owner' and entity_id = :k "
            "order by id desc limit 1"
        ),
        {"k": key},
    ).scalar_one()
    assert "no administrator" in str(audit_row)
    exception_cases.sweep(ledger, ledger.info["slug"], NOW + timedelta(days=10, hours=1))
    assert (
        ledger.execute(
            text("select count(*) from audit_event where action = 'exception.no_owner' and entity_id = :k"), {"k": key}
        ).scalar_one()
        == 1
    )  # reported once a day, not on every sweep


def test_a_job_that_failed_its_last_attempt_gets_a_case_on_the_next_sweep(ledger: Session, outbox: Outbox) -> None:  # noqa: F811
    # E166: the worker may die before it opens the case; the sweep picks the failed job up for the first administrator
    admin = _admin(ledger)
    with tenants.control_engine().begin() as control:
        job_id = int(
            control.execute(
                text(
                    "insert into job (tenant_slug, kind, payload, status, attempts, run_at, last_error) "
                    "values (:t, 'eval_probe_fails', '{}', 'failed', 5, :n, 'the probe raised on purpose') returning id"
                ),
                {"t": ledger.info["slug"], "n": NOW},
            ).scalar_one()
        )

    exception_cases.sweep(ledger, ledger.info["slug"], NOW)

    case = _case_for(ledger, f"job:{job_id}")
    assert (case["kind"], case["assignee"], case["status"]) == ("job_failed", admin, "open")
    assert "eval_probe_fails" in case["title"]


def test_a_person_cannot_close_an_exception_case_by_hand_and_the_recheck_refuses_a_stuck_one(
    ledger: Session, outbox: Outbox
) -> None:  # noqa: F811
    po_no, _ = _goods(ledger, qty="10", price="1000")
    ap = _ap(ledger)
    held = _invoice(ledger, po_no, "10", "1060", number="SW-4", user=ap)
    exception_cases.sweep(ledger, ledger.info["slug"], NOW)
    case = _case_for(ledger, f"invoice:{held.no}")

    with pytest.raises(exception_cases.CaseError, match="still stuck"):
        exception_cases.recheck(ledger, ledger.info["slug"], case["id"], NOW)

    with pytest.raises(exception_cases.CaseError, match="only a failed email"):
        exception_cases.close_email_failed(ledger, case["id"], "handled_otherwise", "x", 1, NOW)


def test_reassigning_a_case_needs_someone_who_may_act_and_the_right_person(ledger: Session, outbox: Outbox) -> None:  # noqa: F811
    po_no, logins = _goods(ledger, qty="10", price="1000")
    ap, ap2 = _ap(ledger), _ap2(ledger)
    done = invoices.enter_invoice(
        ledger,
        invoices.InvoiceIn(
            supplier_code="S1", supplier_invoice_no="SW-5", invoice_date=TODAY,
            supplier_gstin="27AAAAA0000A1Z2", buyer_gstin="29BBBBB0000B1ZP",
            lines=[invoices.InvLine(po_no, 1, D("10"), D("1000"))], total=D("2000"),
        ),
        ap, as_of=TODAY,
    )  # fmt: skip
    assert done.reasons == ["arithmetic_mismatch"]  # an AP person may act on this block
    exception_cases.sweep(ledger, ledger.info["slug"], NOW)
    case = _case_for(ledger, f"invoice:{done.no}")
    assert case["assignee"] == ap

    with pytest.raises(exception_cases.CaseError, match="cannot act"):
        exception_cases.reassign(
            ledger,
            ledger.info["slug"],
            case["id"],
            logins["keeper"],
            "the keeper is closer",
            logins["cfo"],
            NOW,
        )
    with pytest.raises(exception_cases.CaseError, match="reason is needed"):
        exception_cases.reassign(ledger, ledger.info["slug"], case["id"], ap2, " ", logins["cfo"], NOW)
    with pytest.raises(exception_cases.CasePermission):
        exception_cases.reassign(ledger, ledger.info["slug"], case["id"], ap2, "x", logins["keeper"], NOW)  # not above

    result = exception_cases.reassign(ledger, ledger.info["slug"], case["id"], ap2, "a second AP", logins["cfo"], NOW)

    assert result["due_at"]
    assert ledger.execute(text("select assignee from task where id = :i"), {"i": case["id"]}).scalar_one() == ap2
    assert ap2 in [c["user_id"] for c in exception_cases.candidates(ledger, case["id"], NOW)]


def test_a_case_escalates_to_the_manager_and_then_the_managers_manager_on_the_company_calendar(
    ledger: Session, outbox: Outbox
) -> None:  # noqa: F811
    po_no, logins = _goods(ledger, qty="10", price="1000")
    ap = _ap(ledger)
    held = _invoice(ledger, po_no, "10", "1060", number="SW-6", user=ap)
    exception_cases.sweep(ledger, ledger.info["slug"], NOW)
    case = _case_for(ledger, f"invoice:{held.no}")
    due = case["due_at"]

    tasks._escalate(worker.JobContext(id=-1, tenant=ledger.info["slug"], payload={"task_id": case["id"]}, now=due))  # noqa: SLF001

    ledger.expire_all()
    row = ledger.execute(
        text("select assignee, escalation_level, due_at from task where id = :i"),
        {"i": case["id"]},
    ).one()
    assert row[0] == logins["cfo"] and row[1] == 1 and row[2] > due  # U3 escalates to the CFO (U2)
    tasks._escalate(
        worker.JobContext(
            id=-1,
            tenant=ledger.info["slug"],
            payload={"task_id": case["id"]},
            now=row[2],
        )
    )  # noqa: SLF001
    ledger.expire_all()
    row = ledger.execute(
        text("select assignee, escalation_level from task where id = :i"),
        {"i": case["id"]},
    ).one()
    assert row[0] == logins["director"] and row[1] == 2  # then the director (U1)


def test_a_failed_email_is_resolved_by_a_later_mail_for_the_same_document(ledger: Session, outbox: Outbox) -> None:  # noqa: F811
    from p2p.platform import outbox as mail_outbox

    po_no, _ = _goods(ledger, qty="10", price="1000")
    ap = _ap(ledger)
    tasks.create_task(
        ledger, ledger.info["slug"], kind="email_failed", title="An email could not be sent",
        assignee=ap, sla_hours=8, payload={"linked_type": "po", "ref": "NO-SUCH-PO"}, now=NOW,
    )  # fmt: skip
    exception_cases.sweep(ledger, ledger.info["slug"], NOW)
    case = next(c for c in _cases(ledger) if c["kind"] == "email_failed")

    again = mail_outbox.queue_email(
        ledger,
        to="orders@supplier.example",
        subject="The order again",
        body="Please accept",
        linked_type="po",
        linked_ref="NO-SUCH-PO",
    )
    ledger.commit()
    # a queued mail has not gone out yet: send it, a minute after the case was opened (the case's clock is NOW)
    mail_outbox.send_now(ledger.info["slug"], [again], now=NOW + timedelta(minutes=1))
    done = exception_cases.sweep(ledger, ledger.info["slug"], NOW + timedelta(minutes=5))

    assert done["resolved"] >= 1
    assert _case_for(ledger, case["case_key"])["status"] == "done"


def test_a_held_lot_is_resolved_when_it_is_decided(ledger: Session, outbox: Outbox) -> None:  # noqa: F811
    _person(ledger, "Admin", "Admin One")
    ledger.execute(
        text(
            "insert into stock_hold (item_code, location_code, quality, qty, left_qty, reason, source, held_by) "
            "values ('A', 'WH-BLR', 'quarantine', 20, 20, 'seals', 'manual', 'U3')"
        )
    )
    ledger.commit()
    exception_cases.sweep(ledger, ledger.info["slug"], NOW)
    case = next(c for c in _cases(ledger) if c["case_key"].startswith("held_stock:"))
    ledger.execute(
        text("update stock_hold set closed_at = :n where id = :i"),
        {"n": NOW, "i": int(case["case_key"].split(":")[1])},
    )
    ledger.commit()

    exception_cases.sweep(ledger, ledger.info["slug"], NOW + timedelta(minutes=5))

    assert _case_for(ledger, case["case_key"])["status"] == "done"


def test_a_failed_job_is_resolved_when_the_job_has_run(ledger: Session, outbox: Outbox) -> None:  # noqa: F811
    _person(ledger, "Admin", "Admin One")
    with tenants.control_engine().begin() as c:
        job = c.execute(
            text(
                "insert into job (tenant_slug, kind, payload, status, attempts, run_at, last_error) "
                "values (:t, 'raise_test', '{}', 'failed', 5, :n, 'RuntimeError: boom') returning id"
            ),
            {"t": ledger.info["slug"], "n": NOW},
        ).scalar_one()
    exception_cases.open_job_failure(ledger.info["slug"], int(job), "raise_test", 5, "RuntimeError: boom", NOW)
    exception_cases.sweep(ledger, ledger.info["slug"], NOW)
    case = next(c for c in _cases(ledger) if c["kind"] == "job_failed")
    assert case["case_key"] == f"job:{job}"

    with tenants.control_engine().begin() as c:
        c.execute(
            text("update job set status = 'done', finished_at = :n where id = :i"),
            {"n": NOW, "i": int(job)},
        )
    exception_cases.sweep(ledger, ledger.info["slug"], NOW + timedelta(minutes=5))

    assert _case_for(ledger, case["case_key"])["status"] == "done"


def test_failed_restock_job_opens_as_a_job_record_with_a_plain_language_reason(ledger: Session) -> None:
    # Given an older failed daily restock job with internal diagnostics in its case.
    admin = _admin(ledger)
    slug = ledger.info["slug"]
    internal_error = "TypeError: conversion from NoneType to Decimal is not supported"
    with tenants.control_engine().begin() as c:
        job = c.execute(
            text("""
                insert into job (tenant_slug, kind, payload, status, attempts, run_at, last_error)
                values (:t, 'replenishment', '{}', 'failed', 5, :n, :error) returning id
            """),
            {"t": slug, "n": NOW, "error": internal_error},
        ).scalar_one()
    task_id = exception_cases.open_job_failure(slug, job, "replenishment", 5, internal_error, NOW)

    # When the administrator reads the failed-job record.
    response = TestClient(app).get("/api/exceptions?kind=job_failed", headers=_headers(slug, admin, "Admin"))

    # Then the job and retry guidance are shown without the internal error.
    assert response.status_code == 200, response.text
    row = next(item for item in response.json()["rows"] if item["ref"] == f"JOB-{job}")
    assert row["link"] == f"#/audit-jobs/failed-jobs?taskId={task_id}"
    assert row["case"]["job"] == {"title": "Daily restock", "attempts": 5, "status": "failed"}
    assert row["reason"] == "The daily restock run stopped because an item has a missing quantity."
    assert "run again" in row["next_step"] and internal_error not in response.text


def test_a_case_in_one_company_is_never_seen_in_another(ledger: Session, outbox: Outbox) -> None:  # noqa: F811
    po_no, _ = _goods(ledger, qty="10", price="1000")
    _admin(ledger)
    _invoice(ledger, po_no, "10", "1060", number="SW-7")
    exception_cases.sweep(ledger, ledger.info["slug"], NOW)

    other = "d" + uuid.uuid4().hex[:8]
    assert tenants.create_tenant(other, load_reference=False).ok
    try:
        with Session(routing.engine_for(other)) as db_:
            assert db_.execute(text("select count(*) from task where case_key is not null")).scalar_one() == 0
    finally:
        tenants.drop_tenant(other)
