"""E206: the plan-to-RFQ tracker shows one row per plan line and each stage, with the person who acts next.

Independence: the rows are the open production orders in `erp/production_plan.csv`; the stage keys are the design's seven
in their order; the person of every waiting stage is worked out from the company's own organisation data, never from the
tracker:

* the planner (the person holding `planner`) when the plan line waits for the MRP run;
* the storekeeper (the person holding `store`, at the plant first) when the store check waits for a person;
* the request's owner (`request.owner_code`) when the draft request waits to be submitted;
* the pending approval step's approver (`approval_step.approver`) when the request waits for approval;
* the buyer the RFQ names (`rfq.buyer`, an organisation code) when the RFQ waits for its send to be confirmed.

The eval walks the flow one step at a time and reads the tracker after each step. It ends with the RFQ stage waiting for
the buyer, its person named.
"""

from typing import Any

import flow_mrp
import lib
from lib import Outcome
from sqlalchemy import text

ID = "E206"
TITLE = "The plan-to-RFQ tracker: one row per plan line, seven stages in order, and the person each waiting stage names"
REQUIREMENT = (
    "Plan-to-RFQ tracker: one row per open plan line; the stages ERP sync, MRP run, store check, shortages, purchase "
    "request, approval and RFQ in that order, each with its state and record; the waiting stage names the person who "
    "acts next"
)
PREFIX = "e206"
STAGES = ("erp", "mrp", "check", "shortage", "request", "approval", "rfq")


def run(ctx: Any) -> Outcome:
    out = Outcome(True)
    why = flow_mrp.missing_erp()
    if why:
        return flow_mrp.skip(out, why)
    company = flow_mrp.make(PREFIX, with_mrp=True)
    try:
        # the tracker names whoever holds the Planner and Store jobs of the organisation; Apex has neither job as a
        # role of its own (Operations does both), so this company's copy is given them, as data
        for job in ("planner", "store"):
            company.db.execute(
                text("insert into org_user_role (user_code, role, scope_location, scope_department) "
                     "values ('U01', :r, 'ANY', 'ANY')"),
                {"r": job},
            )  # fmt: skip
        company.db.commit()
        _run(out, company)
    finally:
        company.close()
    return out


def _person(company: flow_mrp.Company, role: str) -> str:
    """The name the organisation gives the holder of a role, at the plant first (the tracker's own rule, from the data)."""
    found = None
    # Apex has four roles: Operations holds the planner's and the storekeeper's jobs
    for held in (role, "operations") if role in ("planner", "store") else (role,):
        found = company.db.execute(
            text(
                "select o.name from org_user o join org_user_role r on r.user_code = o.code "
                "where lower(r.role) = lower(:role) order by (o.location_code is not distinct from :loc) desc, o.code "
                "limit 1"
            ),
            {"role": held, "loc": flow_mrp.PLANT},
        ).scalar()
        if found:
            break
    if not found:
        raise AssertionError(f"nobody holds the {role} role")
    return str(found)


def _rows(company: flow_mrp.Company) -> list[dict[str, Any]]:
    from p2p.platform import plan_tracker

    return plan_tracker.lines(company.db)


def _stage(row: dict[str, Any], key: str) -> dict[str, Any]:
    return next(s for s in row["stages"] if s["key"] == key)


def _run(out: Outcome, company: flow_mrp.Company) -> None:
    db = company.db
    plan = flow_mrp.erp_rows("production_plan")
    wanted = [r["order_no"] for r in plan]

    # ---- after the ERP sync: two rows, seven stages each, the MRP run waiting for the planner -------------------
    rows = _rows(company)
    flow_mrp.check(
        out,
        [r["no"] for r in rows] == wanted,
        f"the tracker's rows are {[r['no'] for r in rows]}, the plan {wanted}",
    )
    flow_mrp.check(
        out,
        len(rows) == len(plan),
        f"the tracker has {len(rows)} rows for {len(plan)} plan lines",
    )
    for row in rows:
        flow_mrp.check(
            out,
            tuple(s["key"] for s in row["stages"]) == STAGES,
            f"{row['no']}: the stages are {[s['key'] for s in row['stages']]}, the design's {list(STAGES)}",
        )
        flow_mrp.check(
            out,
            _stage(row, "erp")["state"] == "done",
            f"{row['no']}: the ERP stage is not done after the sync",
        )
        mrp = _stage(row, "mrp")
        flow_mrp.check(
            out,
            mrp["state"] == "waiting" and mrp["who"] == _person(company, "planner"),
            f"{row['no']}: the MRP stage is {mrp['state']} for {mrp['who']}, not waiting for the planner "
            f"{_person(company, 'planner')}",
        )
        flow_mrp.check(out, row["waiting_on"] == _person(company, "planner"),
                       f"{row['no']}: the row waits on {row['waiting_on']}, not the planner")  # fmt: skip

    # ---- after the release: the store check waits for the storekeeper ------------------------------------------
    run = flow_mrp.run_mrp(company)
    flow_mrp.release(company, str(run["no"]))
    rows = _rows(company)
    for row in rows:
        check = _stage(row, "check")
        flow_mrp.check(
            out,
            _stage(row, "mrp")["state"] == "done"
            and check["state"] == "waiting"
            and check["who"] == _person(company, "store"),
            f"{row['no']}: after the release the check stage is {check['state']} for {check['who']}, "
            f"not waiting for the storekeeper {_person(company, 'store')}",
        )
        flow_mrp.check(out, row["waiting_on"] == _person(company, "store"),
                       f"{row['no']}: the row waits on {row['waiting_on']}, not the storekeeper")  # fmt: skip

    # ---- after the storekeeper confirms: the draft request waits for its owner ---------------------------------
    check = flow_mrp.proposed_check(company)
    confirmed = flow_mrp.confirm(company, int(check["id"]))
    request_no = str(confirmed["requests"][0])
    owner_code = str(
        db.execute(
            text("select owner_code from request where no = :n"), {"n": request_no}
        ).scalar_one()
    )
    owner = str(
        db.execute(
            text("select name from org_user where code = :c"), {"c": owner_code}
        ).scalar_one()
    )
    rows = _rows(company)
    for row in rows:
        done_check = _stage(row, "check")
        request = _stage(row, "request")
        flow_mrp.check(
            out,
            done_check["state"] == "done"
            and done_check["who"] == _person(company, "store"),
            f"{row['no']}: the confirmed check names {done_check['who']}, not the storekeeper who confirmed it "
            f"{_person(company, 'store')}",
            "medium",
        )
        flow_mrp.check(
            out,
            _stage(row, "shortage")["state"] == "done",
            f"{row['no']}: the shortage stage is {_stage(row, 'shortage')['state']} after the confirmation",
        )
        flow_mrp.check(
            out,
            request["state"] == "waiting"
            and request["no"] == request_no
            and request["who"] == owner,
            f"{row['no']}: the draft request stage is {request['state']} for {request['who']}; "
            f"{request_no} waits for {owner}",
        )
        flow_mrp.check(
            out,
            row["waiting_on"] == owner,
            f"{row['no']}: the row waits on {row['waiting_on']}, not {owner}",
        )

    # ---- after the owner submits: the approval waits for the person the rule names -----------------------------
    from p2p.approvals import workflow
    from p2p.platform.sod import user

    workflow.submit(
        db,
        company.slug,
        request_no,
        user(company.uid(company.email(owner_code))),
        today=lib.TODAY,
    )
    step = db.execute(
        text(
            "select approver from approval_step where request_no = :n and status = 'pending' order by round, step limit 1"
        ),
        {"n": request_no},
    ).scalar()
    approver = None
    if step is None:
        # a request the platform raised for the store's shortage needs no approval (owner, 9 Dec): submitting it approves it
        flow_mrp.check(
            out,
            db.execute(text("select status from request where no = :n"), {"n": request_no}).scalar() == "approved",
            f"{request_no} has no step waiting and is not approved",
        )
    else:
        approver = str(
            db.execute(text("select name from org_user where code = :c"), {"c": str(step)}).scalar_one()
        )
        rows = _rows(company)
        for row in rows:
            approval = _stage(row, "approval")
            flow_mrp.check(
                out,
                approval["state"] == "waiting" and approval["who"] == approver,
                f"{row['no']}: the approval stage is {approval['state']} for {approval['who']}, not waiting for {approver}",
            )

        # ---- after the approval, before sourcing: the RFQ is the next step, not "Done" -------------------------
        workflow.approve(db, company.slug, request_no, company.uid(company.email(str(step))))
    rows = _rows(company)
    for row in rows:
        flow_mrp.check(
            out,
            row["stage"] == "rfq" and row["state"] in {"todo", "waiting"},
            f"{row['no']}: with only the RFQ left the row says stage {row['stage']} ({row['stage_name']}) and state "
            f"{row['state']}, not the RFQ as the next step",
            "medium",
        )
        flow_mrp.check(
            out,
            _stage(row, "approval")["state"] == "done"
            and _stage(row, "rfq")["state"] == "todo",
            f"{row['no']}: after approval the approval stage is {_stage(row, 'approval')['state']} and the RFQ "
            f"{_stage(row, 'rfq')['state']}",
        )

    # ---- after sourcing: the RFQ waits for the buyer it names --------------------------------------------------
    sourced = flow_mrp.source(company, request_no)
    found = db.execute(
        text("select buyer from rfq where request_no = :n order by no limit 1"),
        {"n": request_no},
    ).scalar()
    if found is None:
        status = db.execute(text("select status from request where no = :n"), {"n": request_no}).scalar()
        out.find("high", f"sourcing {request_no} (now {status}) made no RFQ: {sourced}")
        return
    buyer_code = str(found)
    buyer = str(
        db.execute(
            text("select name from org_user where code = :c"), {"c": buyer_code}
        ).scalar_one()
    )
    rows = _rows(company)
    for row in rows:
        rfq = _stage(row, "rfq")
        flow_mrp.check(
            out,
            rfq["state"] == "waiting" and rfq["who"] == buyer,
            f"{row['no']}: the RFQ stage waits for {rfq['who']}, not the buyer {buyer} who confirms sending",
        )
        flow_mrp.check(
            out,
            row["waiting_on"] == buyer,
            f"{row['no']}: the row waits on {row['waiting_on']}, not {buyer}",
        )
        flow_mrp.check(
            out,
            row["stage"] == "rfq",
            f"{row['no']}: the row's stage is {row['stage']}, the RFQ",
        )

    out.metrics = {
        "plan rows": len(rows),
        "stages per row": len(rows[0]["stages"]) if rows else 0,
        "planner": _person(company, "planner"),
        "storekeeper": _person(company, "store"),
        "request owner": owner,
        "approver": approver or "none needed",
        "rfq buyer": buyer,
    }
    out.notes.append(
        "The RFQ stage's person is the buyer the RFQ names (the category's buyer); the screen shows this stage on the "
        "Quotations screen, where the buyer confirms the send (D42)."
    )
