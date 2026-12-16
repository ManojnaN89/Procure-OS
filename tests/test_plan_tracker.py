"""The plan-to-RFQ chain is visible: one row per plan line through the seven stages, the trace of one record, the
sentence of what happens next, and the three reads the screens use. Read only: nothing here writes to the plan."""

from typing import Any

from fastapi.testclient import TestClient
from sqlalchemy import text
from test_material_requests import MO1, Apex, _orders, apex, company  # noqa: F401 - fixtures

from p2p.main import app
from p2p.platform import plan_tracker
from p2p.platform.sod import user
from p2p.requests import material, stock_check

client = TestClient(app)


def _plan(apex: Apex) -> dict[str, Any]:
    """A plan line with a released MRP run whose store check is waiting for the storekeeper."""
    apex.db.execute(text("delete from mrp_line"))
    apex.db.execute(text("delete from mrp_run"))
    apex.db.commit()
    _orders(apex, {"PRO-CKN-2627-00001": ("2026-12-05", MO1)})
    run_id = apex.db.execute(
        text("insert into mrp_run (no, status, parameters) values ('MRP-T1', 'released', '{}'::jsonb) returning id")
    ).scalar_one()
    for line_no, (item, make_or_buy, qty) in enumerate((("FG-01", "make", "50"), ("RM-06", "buy", "60")), start=1):
        apex.db.execute(
            text(
                "insert into mrp_line (run_id, line_no, item_code, item_name, level, make_or_buy, pegged_order_no, "
                "need_date, gross, net, planned_qty, uom, order_by) values "
                "(:r, :n, :item, :item, :level, :kind, 'PRO-CKN-2627-00001', '2026-12-05', :qty, :qty, :qty, 'nos', '2026-11-28')"
            ),
            {"r": run_id, "n": line_no, "item": item, "level": line_no - 1, "kind": make_or_buy, "qty": qty},
        )
    apex.db.commit()
    material.store_check(apex.db, user(apex.uid("store")), tenant=apex.slug)
    (check,) = stock_check.pending(apex.db)
    return {"plan_no": "PRO-CKN-2627-00001", "run_no": "MRP-T1", "check_no": str(check["no"])}


def test_one_row_per_plan_line_with_its_stage_states(apex: Apex) -> None:
    # given a plan line, a released MRP run and a store check proposed for the storekeeper
    plan = _plan(apex)

    # when the tracker is read
    rows = plan_tracker.lines(apex.db)

    # then one row, at the store check, waiting for Sunil Pawar
    assert len(rows) == 1
    row = rows[0]
    assert row["plan_no"] == plan["plan_no"] == "PRO-CKN-2627-00001"
    assert row["item_code"] == "FG-01" and row["qty"] == "50"
    assert {s["key"]: s["state"] for s in row["stages"]} == {
        "erp": "done",
        "mrp": "done",
        "check": "waiting",
        "shortage": "todo",
        "request": "todo",
        "approval": "todo",
        "rfq": "todo",
    }
    assert row["stage"] == "check"
    assert row["waiting_on"] == "Sunil Pawar"
    assert next(s for s in row["stages"] if s["key"] == "mrp")["no"] == plan["run_no"]
    assert next(s for s in row["stages"] if s["key"] == "check")["no"] == plan["check_no"]


def test_the_chain_walks_plan_to_rfq_and_marks_the_record(apex: Apex) -> None:
    plan = _plan(apex)

    trace = plan_tracker.chain(apex.db, "check", plan["check_no"])

    assert trace["plan_no"] == "PRO-CKN-2627-00001"
    assert [r["kind"] for r in trace["rows"]] == [k for k, _ in plan_tracker.STAGES]
    assert [r["kind"] for r in trace["rows"] if r["current"]] == ["check"]
    assert trace["rows"][1]["no"] == plan["run_no"]
    assert trace["rows"][2]["href"] == f"#/store-check/{plan['check_no']}"
    # the MRP run itself finds the same plan line, and its own stage is the one marked
    run_trace = plan_tracker.chain(apex.db, "mrp", plan["run_no"])
    assert run_trace["plan_no"] == "PRO-CKN-2627-00001"
    assert [r["kind"] for r in run_trace["rows"] if r["current"]] == ["mrp"]


def test_the_plan_line_traces_to_the_stage_it_stands_at(apex: Apex) -> None:
    _plan(apex)

    trace = plan_tracker.chain(apex.db, "plan", "PRO-CKN-2627-00001")

    assert [r["kind"] for r in trace["rows"] if r["current"]] == ["check"]
    assert plan_tracker.lines(apex.db, plan_no="MO-NOPE") == []


def test_whats_next_names_the_person_and_the_screen(apex: Apex) -> None:
    plan = _plan(apex)

    nxt = plan_tracker.next_step(apex.db, "check", plan["check_no"])

    assert "Sunil Pawar" in nxt["message"]
    assert nxt["screen"] == f"#/store-check/{plan['check_no']}"
    assert nxt["stage"] == "check"
    # and after the storekeeper confirms, the next sentence is about the draft request
    stock_check.confirm(apex.db, user(apex.uid("store")), _id(apex, plan["check_no"]), tenant=apex.slug)
    after = plan_tracker.next_step(apex.db, "check", plan["check_no"])
    assert "draft" in after["message"].lower()
    assert after["screen"].startswith("#/requisitions/")


def test_the_three_reads_answer_json_and_a_missing_record_says_so(apex: Apex) -> None:
    plan = _plan(apex)
    headers = apex.headers("store", "Store")

    listed = client.get("/api/trace/plan", headers=headers)
    assert listed.status_code == 200
    assert listed.json()["count"] == 1 and listed.json()["lines"][0]["plan_no"] == "PRO-CKN-2627-00001"

    one = client.get(f"/api/trace/chain/check/{plan['check_no']}", headers=headers)
    assert one.status_code == 200 and len(one.json()["rows"]) == 7

    nxt = client.get(f"/api/trace/next/check/{plan['check_no']}", headers=headers)
    assert nxt.status_code == 200 and "Sunil Pawar" in nxt.json()["message"]

    missing = client.get("/api/trace/chain/check/SC-NOPE", headers=headers)
    assert missing.status_code == 404
    assert "store check" in missing.json()["detail"].lower()

    # the strip on every record page asks about records raised by hand too: it is answered with an empty chain, not a
    # failed request in the browser's console
    off_plan = client.get("/api/trace/chain/request/REQ-NOPE?soft=true", headers=headers)
    assert off_plan.status_code == 200
    assert off_plan.json()["rows"] == [] and off_plan.json()["title"] is None

    no_run = client.get("/api/trace/next/mrp/MRP-NOPE", headers=headers)
    assert no_run.status_code == 404 and "mrp run" in no_run.json()["detail"].lower()

    nothing_next = client.get("/api/trace/next/request/REQ-NOPE?soft=true", headers=headers)
    assert nothing_next.status_code == 200 and nothing_next.json()["message"] == ""


def test_another_company_is_never_in_this_chain(apex: Apex) -> None:
    # a login of this company reads this company's chain only; the tenant session decides, as everywhere
    plan = _plan(apex)
    headers = apex.headers("store", "Store")
    rows = client.get("/api/trace/plan", headers=headers).json()["lines"]
    assert [r["plan_no"] for r in rows] == [plan["plan_no"]]
    assert client.get("/api/trace/plan").status_code == 401


def test_given_a_sent_rfq_when_mrp_and_stock_are_rechecked_then_the_plan_keeps_its_completed_path(apex: Apex) -> None:
    plan = _plan(apex)
    check_id = _id(apex, plan["check_no"])
    (request_no,) = stock_check.confirm(apex.db, user(apex.uid("store")), check_id, tenant=apex.slug)["requests"]
    assert plan_tracker.chain(apex.db, "request", request_no)["stage"] == "request"

    apex.db.execute(text("update request set status = 'approved' where no = :n"), {"n": request_no})
    apex.db.execute(
        text("insert into rfq (no, request_no, due_date, status) values ('RFQ-TRACE', :n, '2026-12-07', 'sent')"),
        {"n": request_no},
    )
    apex.db.execute(
        text(
            "insert into stock_check (no, mr_no, as_of, trigger) "
            "select 'SC-TRACE-NEW', mr_no, as_of, 'event' from stock_check where id = :id"
        ),
        {"id": check_id},
    )
    newer_run = apex.db.execute(text("insert into mrp_run (no) values ('MRP-TRACE-NEW') returning id")).scalar_one()
    apex.db.execute(
        text(
            "insert into mrp_line (run_id, line_no, item_code, level, pegged_order_no, need_date, gross, net, "
            "planned_qty, uom, order_by) select :r, l.line_no, l.item_code, l.level, l.pegged_order_no, l.need_date, "
            "l.gross, l.net, l.planned_qty, l.uom, l.order_by from mrp_line l join mrp_run r on r.id = l.run_id "
            "where r.no = :previous"
        ),
        {"r": newer_run, "previous": plan["run_no"]},
    )

    (line,) = plan_tracker.lines(apex.db, plan_no=plan["plan_no"])
    trace = plan_tracker.chain(apex.db, "request", request_no)

    assert line["stage"] == trace["stage"] == "done"
    assert all(stage["state"] == "done" for stage in line["stages"])
    assert trace["rows"][2]["no"] == plan["check_no"]
    assert trace["rows"][-1]["no"] == "RFQ-TRACE"
    apex.db.rollback()


def _id(apex: Apex, no: str) -> int:
    return int(apex.db.execute(text("select id from stock_check where no = :n"), {"n": no}).scalar_one())


def test_a_request_waiting_with_no_approver_says_an_approver_never_none(apex: Apex) -> None:
    # given a request from the store check, submitted with no pending approval step and no owner
    plan = _plan(apex)
    (request_no,) = stock_check.confirm(
        apex.db, user(apex.uid("store")), _id(apex, plan["check_no"]), tenant=apex.slug
    )["requests"]
    apex.db.execute(text("update request set status = 'submitted', owner_code = null where no = :n"), {"n": request_no})

    # when the tracker reads the approval stage
    (line,) = plan_tracker.lines(apex.db, plan_no=plan["plan_no"])
    approval = next(s for s in line["stages"] if s["key"] == "approval")

    # then it waits for "an approver", and the word None is nowhere in the row
    assert approval["state"] == "waiting"
    assert approval["detail"] == "waiting for an approver to approve"
    words = " ".join(str(approval[k]) for k in ("detail", "action", "who") if approval.get(k))
    assert "None" not in words and approval["action"] == "an approver approves it"
    assert line["waiting_on"] != "None"
    apex.db.rollback()
