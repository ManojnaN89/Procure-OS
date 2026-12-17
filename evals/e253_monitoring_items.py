"""E253: the monitoring items reach the right person through the case the platform already keeps for a stuck item.

Independence: the person each item is for comes from the masters (`department.head_user` for a draft's owner) or from
the permission the work needs; the failed job is the worker's own case (`open_job_failure`). The eval checks that each of
the four items is a row of the exceptions screen with an owner and one open case, that the store's confirmation of a
lower figure reaches the buyer, not the person who confirmed it.
"""

from datetime import date, datetime, time, timedelta
from typing import Any

import flow_plan
import lib
from lib import Outcome
from sqlalchemy import text

ID = "E253"
TITLE = "The monitoring items: an unconfirmed check, a discrepancy, a draft nobody submitted and a failed job each reach a person"
REQUIREMENT = (
    "Monitoring: an unconfirmed stock check, a check confirmed lower than the books, a draft request nobody submitted "
    "and a failed background job each become a row of the exceptions screen with an owner and one open case"
)
PREFIX = "e253"
LATER = date(2026, 12, 4)  # a few working days after the reset's checks were proposed
NOW = datetime(2026, 12, 4, 10, 0)


def run(ctx: Any) -> Outcome:
    out = Outcome(True)
    company = flow_plan.make(PREFIX)
    try:
        _run(out, company)
    finally:
        flow_plan.unpin()
        company.close()
    return out


def _rows(company: Any, user_id: int) -> list[dict[str, Any]]:
    from p2p.formulas.calendar import business_today
    from p2p.platform import exceptions, reference

    return exceptions.for_user(
        company.db, user_id, business_today(), reference.calendar_for(company.db)
    )


def _run(out: Outcome, company: Any) -> None:
    from p2p.formulas.calendar import IST
    from p2p.platform import exception_cases, tenants
    from p2p.platform.sod import user
    from p2p.receiving.stock import post_count
    from p2p.requests import stock_check

    db = company.db
    proposed = [
        str(r[0])
        for r in db.execute(
            text("select no from stock_check where status = 'proposed' order by no")
        )
    ]  # the checks the reset proposed on the plan, left waiting
    flow_plan.check(out, bool(proposed), "the reset left no stock check waiting")
    flow_plan.pin(LATER)
    now = NOW.replace(tzinfo=IST)

    store = company.login("store")
    viewer = company.login("manager")  # the exceptions screen is the Manager's
    waiting = [
        r for r in _rows(company, viewer) if r["kind"] == "stock_check_unconfirmed"
    ]
    flow_plan.check(
        out,
        {r["ref"] for r in waiting} == set(proposed),
        f"the store sees {sorted(r['ref'] for r in waiting)} as unconfirmed, expected {proposed}",
    )
    if waiting:
        row = waiting[0]
        flow_plan.check(
            out,
            row["owner"] == "Store" and bool(row["next_step"]),
            f"the row's owner is {row['owner']}",
        )
        flow_plan.check(
            out,
            row["link"] == f"#/store-check/{row['ref']}",
            f"the row links to {row['link']}",
        )

    # each waiting check is one case, before it is answered
    first = exception_cases.sweep(db, company.slug, now)
    cases = db.execute(
        text(
            "select case_key, assignee from task where case_key is not null and status = 'open'"
        )
    ).all()
    keys = {r[0] for r in cases}
    for no in proposed:
        flow_plan.check(
            out,
            f"stock_check_unconfirmed:{no}" in keys,
            f"the unconfirmed check {no} has no case",
        )
    again = exception_cases.sweep(db, company.slug, now + timedelta(minutes=5))
    after_keys = {
        r[0]
        for r in db.execute(
            text("select case_key from task where case_key is not null")
        )
    }
    flow_plan.check(
        out,
        again["created"] == 0,
        f"a second sweep made {again['created']} more cases: {sorted(after_keys - keys)}",
    )

    # confirming them (the store's own answer) raises the requests as drafts: their owner is the department's head
    flow_plan.confirm_all(company)
    # a request is stamped with the database's own clock, not the pinned business day: it is dated four days before
    # the day the eval looks (two working days is what a draft may wait)
    db.execute(
        text("update request set created_at = :t where status = 'draft'"),
        {"t": datetime.combine(LATER - timedelta(days=4), time(10, 0), tzinfo=IST)},
    )
    db.commit()
    head = flow_plan.department_head()
    head_login = company.uid(company.email(head))
    drafts = [r for r in _rows(company, head_login) if r["kind"] == "draft_request"]
    flow_plan.check(out, bool(drafts), "the department's head sees no draft request")
    if drafts:
        row = drafts[0]
        owner = db.execute(
            text("select owner_code from request where no = :n"), {"n": row["ref"]}
        ).scalar_one()
        flow_plan.check(
            out,
            str(owner) == head,
            f"the draft {row['ref']} is owned by {owner}, the department's head is {head}",
        )
        flow_plan.check(out, row["mine"], "the draft's owner cannot act on it")

    # a check answered lower than the books: a discrepancy, and not for the person who answered it. A difference the
    # company posts by itself (below `count_auto_value`) is no discrepancy, so the limit is set to nothing: any
    # difference waits for a second person
    db.execute(
        text("insert into org_setting (key, value) values ('count_auto_value', '0.01') "
             "on conflict (key) do update set value = '0.01'")
    )  # fmt: skip
    db.commit()
    stock_check.propose(db, user(store), tenant=company.slug, trigger="manual")
    check_id, no = db.execute(
        text(
            "select id, no from stock_check where status = 'proposed' order by id desc limit 1"
        )
    ).one()
    line = next(
        ln
        for ln in db.execute(
            text(
                "select mr_line_id, item_code, location_code, usable from stock_check_line "
                "where check_id = :c order by need_by, id"
            ),
            {"c": int(check_id)},
        ).mappings()
        if ln["usable"] > 0
    )
    stock_check.correct(
        db,
        user(store),
        int(check_id),
        int(line["mr_line_id"]),
        line["usable"] - lib.D("1"),
        "one short",
    )
    stock_check.confirm(db, user(store), int(check_id), tenant=company.slug)
    found = [
        r
        for r in _rows(company, viewer)
        if r["kind"] == "stock_discrepancy" and r["ref"] == str(no)
    ]
    flow_plan.check(out, bool(found), f"the store sees no discrepancy for {no}")
    if found:
        flow_plan.check(
            out,
            not found[0]["mine"],
            "the person who confirmed the lower figure may count it themselves",
        )
    # and the buyer has a case for it, since the lower figure is what the shortage is bought on
    cases = db.execute(
        text("select assignee from task where case_key like 'stock_discrepancy:%' and status in ('open', 'overdue')")
    ).all()
    flow_plan.check(
        out,
        bool(cases) and int(cases[0][0]) == company.login("buyer"),
        f"the lower figure of {no} has no case for the buyer: {cases}",
    )
    post_count(
        db, company.uid(company.email(head)), str(line["item_code"]), str(line["location_code"]),
        line["usable"] - lib.D("1"), "counted",
    )  # fmt: skip
    gone = [
        r
        for r in _rows(company, viewer)
        if r["kind"] == "stock_discrepancy" and r["ref"] == str(no)
    ]
    flow_plan.check(
        out,
        not gone,
        "the discrepancy is still there after a second person counted the shelf",
    )

    # a background job that failed: the worker's own case, for the first administrator
    with tenants.control_engine().begin() as c:
        job = c.execute(
            text(
                "insert into job (tenant_slug, kind, payload, status, attempts, run_at, last_error) "
                "values (:t, 'eval_failed', '{}', 'failed', 5, :n, 'RuntimeError: eval') returning id"
            ),
            {"t": company.slug, "n": now},
        ).scalar_one()
    exception_cases.open_job_failure(
        company.slug, int(job), "eval_failed", 5, "RuntimeError: eval"
    )

    admin = company.login("admin")
    jobs = [r for r in _rows(company, admin) if r["kind"] == "job_failed"]
    flow_plan.check(
        out,
        any(r["ref"] == f"JOB-{job}" for r in jobs),
        f"no failed-job row for job {job}",
    )

    second = exception_cases.sweep(db, company.slug, now + timedelta(minutes=6))
    after = {
        r[0]
        for r in db.execute(
            text(
                "select case_key from task where case_key is not null and status = 'open'"
            )
        )
    }
    flow_plan.check(
        out, any(k.startswith("job:") for k in after), "the failed job has no case"
    )
    flow_plan.check(
        out,
        len([k for k in after if k.startswith("draft_request:")]) == len(drafts),
        f"{len([k for k in after if k.startswith('draft_request:')])} draft cases for {len(drafts)} drafts",
    )

    out.metrics = {
        "unconfirmed checks": len(waiting),
        "drafts whose owner is the department head": len(drafts),
        "cases opened": first["created"],
        "open cases": len(after),
        "second sweep created": second["created"],
    }
