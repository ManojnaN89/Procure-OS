"""ERP stage routing and sync delivery use the existing tenant and synthetic shop fixtures."""

import json
from datetime import UTC, date, datetime, time, timedelta
from unittest.mock import Mock

import pytest
from sqlalchemy import text
from sqlalchemy.orm import Session
from test_erp_sync import OPEN_POS, Shop, _write
from test_erp_sync import shop as shop

from p2p.agents import autopilot
from p2p.erp import freshness, jobs, sync
from p2p.formulas.calendar import business_now, business_today, pin_today, today_is_pinned
from p2p.platform import audit, worker
from p2p.platform.sod import user


def test_required_feed_ages_from_the_export_and_rejected_rows_cannot_advance_it(shop: Shop) -> None:
    # Given a required feed with no observation and a file exported at a pinned time
    exported = datetime(2026, 11, 7, 5, tzinfo=UTC)
    config = {"dataset": str(shop.folder), "exported_at": exported.isoformat()}
    connection = sync.set_connection(shop.db, user(shop.admin), tenant=shop.slug, kind="simulated", config=config)
    assert freshness.state(shop.db, "stock", exported, connection_id=connection, required=True).stale
    shop.sync(entities=["item_master"], now=exported)
    stock_file = shop.folder / "erp" / "stock_on_hand.csv"
    stock_file.write_text("item_code,location_code,qty\n", encoding="utf-8")

    # When a complete empty file is read twice and another reader sees a rejected newer export
    first = shop.sync(entities=["stock"], now=exported)
    freshness.set_threshold(shop.db, user(shop.admin), "stock", 24, connection_id=connection, reason="daily stock")
    repeated = shop.sync(entities=["stock"], now=exported + timedelta(days=1, seconds=1))
    config["exported_at"] = (exported + timedelta(days=1)).isoformat()
    sync.set_connection(shop.db, user(shop.admin), tenant=shop.slug, kind="simulated", config=config)
    stock_file.write_text("item_code,location_code,qty\nNO-ITEM,PLT,1\n", encoding="utf-8")
    rejected = shop.sync(entities=["stock"], now=exported + timedelta(days=1, seconds=1))

    # Then freshness advances for the empty feed and compares age at full precision
    def at(hours: int, seconds: int = 0) -> freshness.State:
        return freshness.state(
            shop.db,
            "stock",
            exported + timedelta(hours=hours, seconds=seconds),
            connection_id=connection,
            required=True,
        )

    assert first["status"] == "complete" and first["records"] == []
    assert not at(24).stale and at(24, 1).stale
    assert repeated["entities"]["stock"]["stale"]
    assert rejected["status"] == "failed"
    assert at(24, 1).last_synced_at == exported

    # A 48-hour policy has the same inclusive boundary.
    freshness.set_threshold(shop.db, user(shop.admin), "stock", 48, connection_id=connection, reason="new export SLA")
    assert not at(48).stale and at(48, 1).stale


def test_only_complete_local_syncs_run_mrp_and_duplicate_jobs_do_not_recompute(
    shop: Shop,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Given a local planning company with a complete set of prerequisites
    modes = {"mrp": "local", "po": "erp"}
    monkeypatch.setattr(autopilot, "stage_mode", lambda db, stage, on: modes.get(stage, "off"))
    monkeypatch.setattr(autopilot, "may_do", lambda *args, **kwargs: {"allowed": True})
    now = business_now()

    # When a complete run, a duplicate delivery, an ERP-owned run and an off run arrive
    first = shop.sync(now=now)
    context = worker.JobContext(1, shop.slug, {"run_id": first["id"], "connection_id": shop.connection}, now)
    jobs._run_mrp(context)
    jobs._run_mrp(context)
    for mode in ("erp", "off"):
        modes["mrp"] = mode
        other = shop.sync(now=now)
        jobs._run_mrp(worker.JobContext(2, shop.slug, {"run_id": other["id"], "connection_id": shop.connection}, now))

    # Then the result committed only once and belongs to the complete local run
    assert first["status"] == "complete"
    assert shop.db.execute(text("select count(*) from mrp_run")).scalar() == 1
    assert shop.db.execute(text("select id from erp_sync_run where mrp_completed")).scalar() == first["id"]


def test_local_receipts_and_finance_feeds_remain_read_only(shop: Shop, monkeypatch: pytest.MonkeyPatch) -> None:
    # Given ERP facts referring to an existing PO and a local receiving and invoice workflow
    monkeypatch.setattr(autopilot, "stage_mode", lambda db, stage, on: "erp" if stage == "po" else "local")
    _write(shop.folder, pos=OPEN_POS)
    shop.taxed()
    shop.sync(entities=["open_po"])
    files = shop.folder / "erp"
    (files / "goods_receipt.csv").write_text(
        "erp_receipt_no,erp_line,po_no,po_line_no,received_on,qty_received\nERP-GR-1,1,PO-9001,1,2026-11-06,1\n",
        encoding="utf-8",
    )
    (files / "invoice.csv").write_text(
        "supplier_code,invoice_no,invoice_date,po_no,taxable,gst,total,currency,status\n"
        "SUP-001,EXT-INV-1,2026-11-06,PO-9001,38,6.84,44.84,INR,booked\n",
        encoding="utf-8",
    )
    (files / "payment_status.csv").write_text(
        "payment_ref,invoice_no,supplier_code,status,amount,currency,paid_on,as_of\n"
        "EXT-PAY-1,EXT-INV-1,SUP-001,paid,44.84,INR,2026-11-06,2026-11-06\n",
        encoding="utf-8",
    )

    # When the same observations are synced twice
    entities = ["goods_receipts", "invoices", "payment_status"]
    first = shop.sync(entities=entities)
    second = shop.sync(entities=entities)

    # Then both runs are clean and the history contains only external evidence
    assert first["outcome_counts"]["loaded"] == 3 and second["outcome_counts"]["unchanged"] == 3
    assert shop.db.execute(text("select count(*) from goods_receipt")).scalar() == 0
    assert shop.db.execute(text("select count(*) from invoice")).scalar() == 0
    assert shop.db.execute(text("select count(*) from payment")).scalar() == 0
    assert shop.db.execute(text("select count(*) from erp_document_observation")).scalar() == 3


def test_a_scheduled_slot_survives_duplicate_delivery_and_manual_sync(shop: Shop) -> None:
    # Given a replay simulator with :15 hourly slots
    now = datetime(2026, 11, 7, 4, 15, tzinfo=UTC)
    config = {"scheduled_simulation": True, "dataset": str(shop.folder), "exported_at": now.isoformat()}
    connection = sync.set_connection(shop.db, user(shop.admin), tenant=shop.slug, kind="simulated", config=config)
    old = jobs.policy(shop.db, connection)
    changed = jobs.set_schedule(
        shop.db,
        user(shop.admin),
        connection,
        tenant=shop.slug,
        cadence="hourly",
        local_time="00:15",
        time_zone="UTC",
        expected_revision=old.revision,
        reason="hourly replay",
    )
    payload = {"connection_id": connection, "slot": now.isoformat(), "revision": changed.revision}

    # When the scheduled job is delivered twice and Sync now runs in between slots
    context = worker.JobContext(1, shop.slug, payload, now)
    jobs._run(context)
    jobs._run(context)
    sync.sync(shop.db, audit.SYSTEM, connection_id=connection, now=now + timedelta(minutes=15))

    # Then the scheduler owns exactly one run for that slot and queues 05:15
    assert shop.db.execute(text("select count(*) from erp_sync_run where trigger = 'schedule'")).scalar() == 1
    rows = shop.db.execute(text("select trigger from erp_sync_run order by id")).scalars().all()
    assert rows == ["schedule", "manual"]
    with worker.tenants.control_engine().begin() as control:
        queued = control.execute(
            text("select count(*) from job where tenant_slug = :t and payload @> cast(:p as jsonb)"),
            {"t": shop.slug, "p": json.dumps({"slot": (now + timedelta(hours=1)).isoformat()})},
        ).scalar()
    assert queued == 1


def test_an_erp_job_delivered_before_its_slot_keeps_the_schedule(monkeypatch: pytest.MonkeyPatch) -> None:
    # Given a 05:00 IST daily sync and a worker clock pinned before the delivered slot
    first = datetime(2026, 11, 7, 23, 30, tzinfo=UTC)
    pinned_now = first - timedelta(hours=1)
    schedule = jobs.Schedule(1, "daily", time(5), "Asia/Kolkata", 1, date.min)
    payload = {"connection_id": schedule.connection_id, "slot": first.isoformat(), "revision": schedule.revision}
    connection = {"kind": "simulated", "config": {"scheduled_simulation": True}}
    pull = Mock()
    enqueue = Mock()
    monkeypatch.setattr(jobs.routing, "engine_for", Mock(return_value=None))
    monkeypatch.setattr(jobs, "policy", Mock(return_value=schedule))
    monkeypatch.setattr(sync, "_connection", Mock(return_value=connection))
    monkeypatch.setattr(sync, "sync", pull)
    monkeypatch.setattr(worker, "enqueue", enqueue)

    # When the worker delivers the slot early
    worker.HANDLERS[jobs.JOB](worker.JobContext(1, "apex", payload, pinned_now))

    # Then no pull runs early, and the next daily slot is queued under its own key
    next_slot = first + timedelta(days=1)
    successor = {**payload, "slot": next_slot.isoformat()}
    pull.assert_not_called()
    enqueue.assert_called_once_with(
        "apex", jobs.JOB, successor, next_slot, key=f"connection:1:1:{next_slot.isoformat()}"
    )

    # When the successor is delivered on time, its pull runs for that slot
    worker.HANDLERS[jobs.JOB](worker.JobContext(2, "apex", successor, next_slot))
    assert pull.call_count == 1
    assert pull.call_args.kwargs["scheduled_for"] == next_slot


def test_erp_receipt_changes_are_refused_and_explicit_reversal_is_idempotent(shop: Shop) -> None:
    # Given an ERP-owned receiving stage and an existing ERP order
    _write(shop.folder, pos=OPEN_POS)
    shop.taxed()
    assert shop.sync(entities=["open_po"])["outcome_counts"]["loaded"] == 1
    feed = shop.folder / "erp" / "goods_receipt.csv"
    header = "erp_receipt_no,erp_line,po_no,po_line_no,received_on,qty_received,reverses\n"
    feed.write_text(header + "ERP-GR-7,1,PO-9001,1,2026-11-06,4,\n", encoding="utf-8")
    initial = shop.sync(entities=["goods_receipts"])

    # When the posted quantity is edited, then a separate reversal is sent twice
    feed.write_text(header + "ERP-GR-7,1,PO-9001,1,2026-11-06,5,\n", encoding="utf-8")
    edited = shop.sync(entities=["goods_receipts"])
    feed.write_text(header + "ERP-GR-8,1,,,2026-11-06,,ERP-GR-7\n", encoding="utf-8")
    reversal = shop.sync(entities=["goods_receipts"])
    again = shop.sync(entities=["goods_receipts"])

    # Then the change refused, with exactly one posted and reversed receipt
    assert initial["outcome_counts"]["loaded"] == 1
    assert edited["outcome_counts"]["rejected"] == 1 and "qty_received" in edited["records"][0]["reason"]
    assert reversal["outcome_counts"]["loaded"] == again["outcome_counts"]["unchanged"] == 1
    assert shop.db.execute(text("select count(*) from goods_receipt where status = 'reversed'")).scalar() == 1


def test_a_second_tenant_cannot_read_the_first_tenants_sync_or_threshold(shop: Shop, tmp_path) -> None:
    # Given a first company with a run and an explicit freshness threshold
    run = shop.sync(entities=["item_master"])
    freshness.set_threshold(shop.db, user(shop.admin), "item_master", 24, reason="this company's policy")

    # When the same run ID and freshness policy are read in a second company's own session
    other = Shop(tmp_path / "other-company")
    try:
        with pytest.raises(sync.ErpError, match="no such sync run"):
            sync.run_detail(other.db, run["id"])
        other_policy = freshness.state(other.db, "item_master", connection_id=other.connection)

        # Then the second company sees neither the run nor the first company's settings
        assert other_policy.last_synced_at is None and other_policy.threshold_hours == 168
    finally:
        other.db.close()


def test_pinned_day_controls_freshness_age_and_the_next_schedule_slot(monkeypatch: pytest.MonkeyPatch) -> None:
    # Given a stock snapshot and a versioned daily schedule
    fresh_db = Mock(spec=Session)
    observation = Mock()
    observation.mappings.return_value.first.return_value = {
        "connection_id": 1,
        "last_synced_at": datetime(2031, 1, 2, 3, 30, tzinfo=UTC),
    }
    threshold = Mock()
    threshold.mappings.return_value.first.return_value = {"threshold_hours": 24, "revision": 1}
    fresh_db.execute.side_effect = [observation, threshold, observation, threshold]

    schedule_db = Mock(spec=Session)
    schedule_db.execute.return_value.mappings.return_value.first.return_value = {
        "connection_id": 1,
        "cadence": "daily",
        "local_time": time(5),
        "time_zone": "Asia/Kolkata",
        "revision": 1,
        "effective_from": date(2031, 1, 1),
    }
    monkeypatch.setattr(sync, "_connection", lambda db, connection_id: {"kind": "sftp", "config": {}})
    enqueue = Mock()
    monkeypatch.setattr(jobs.worker, "enqueue", enqueue)

    # When the same snapshot and schedule are read on two different pinned days
    original_day = business_today() if today_is_pinned() else None
    try:
        for day, age, stale in ((3, 24, False), (4, 48, True)):
            pinned = date(2031, 1, day)
            pin_today(pinned)
            state = freshness.state(fresh_db, "stock", connection_id=1, required=True)
            jobs.schedule(schedule_db, "apex", 1)

            # Then freshness uses 09:00 IST and the next 05:00 slot is on the following local day.
            assert (state.hours_old, state.stale) == (age, stale)
            assert enqueue.call_args.args[3] == datetime(2031, 1, day, 23, 30, tzinfo=UTC)
            assert fresh_db.execute.call_args.args[1]["day"] == pinned
            assert schedule_db.execute.call_args.args[1]["day"] == pinned
    finally:
        pin_today(original_day)
