"""E252: the planning triggers find what moved the plan, tell the planner, and ask for nothing.

Independence: the conditions come from the dataset's own files — the production plan (`inputs/production_order.csv`), the
shortfall per order that the dataset's truth file states (`truth/truth_stock_requests.csv`), and the plan change in
`changes/A3-earlier/` read row by row against the plan. The eval does not recompute a quantity with the platform's
formulas; it checks who is told, which order and date the task names, which items it says are short and by how much, that
one signal is one task, and that the sweep asked for nothing, ordered nothing and set nothing aside.
"""

from datetime import date
from typing import Any

import flow_mrp
import flow_plan
from lib import Outcome

ID = "E252"
TITLE = "The planning triggers: a plan the ERP changed and a need date that has arrived each become one task for the planner"
REQUIREMENT = (
    "Planning triggers: a changed ERP plan and a need date at risk each become one task for the planner with the plan's "
    "own order, date and short items; one signal is one task; the trigger never raises demand, orders or reserves stock"
)
PREFIX = "e252"
LATE = date(
    2026, 12, 20
)  # after every need date in the plan, so each order's need date has arrived


def run(ctx: Any) -> Outcome:
    out = Outcome(True)
    company = flow_plan.make(PREFIX)
    try:
        flow_plan.pin(date(2026, 11, 23))
        flow_plan.confirm_all(
            company
        )  # the store answers the check the reset proposed: the stock is set aside
        _need_dates(out, company)
        _plan_change(out, company)
    finally:
        flow_plan.unpin()
        company.close()
    return out


def _plan_change(out: Outcome, company: flow_mrp.Company) -> None:
    """The ERP's change file, imported today: one signal per import, naming the document whose need date moved."""
    from datetime import datetime

    from p2p.formulas.calendar import IST
    from p2p.platform.sod import user
    from p2p.requests import demand

    changed = flow_plan.changed_rows("A3-earlier")
    flow_plan.check(out, bool(changed), "the change folder says nothing moved")
    flow_plan.pin(
        date(2026, 11, 24)
    )  # the change is applied the day after the check was answered: its new need date (3 Dec) is still ahead
    report = demand.import_demand(
        company.db, flow_plan.change_folder("A3-earlier"),
        actor=user(company.login("store")), tenant=company.slug,
    )  # fmt: skip
    flow_plan.check(
        out,
        not report.rejected,
        f"the change import left rows out: {report.rejected[:2]}",
    )
    flow_plan.check(
        out,
        report.rows_changed >= len(changed),
        f"the import applied {report.rows_changed} changed rows of {len(changed)} in the file",
    )

    flow_plan.signals(company)
    tasks = [
        t
        for t in flow_plan.signal_tasks(company)
        if t["payload"]["signal"] == "plan_changed"
    ]
    flow_plan.check(
        out, len(tasks) == 1, f"{len(tasks)} tasks for one changed plan, expected one"
    )
    if not tasks:
        return
    task = tasks[0]
    for change in changed:
        flow_plan.check(
            out,
            change.doc_no in task["title"],
            f"the plan-change task does not name {change.doc_no}: {task['title']}",
        )
    flow_plan.check(
        out,
        set(task["payload"]["what"]) == {c.what for c in changed},
        f"the task's words are {task['payload']['what']}, the file says {sorted({c.what for c in changed})}",
    )
    flow_plan.check(
        out,
        int(task["assignee"]) == company.login("planner"),
        "the plan change was not given to the planner",
    )


def _need_dates(out: Outcome, company: flow_mrp.Company) -> None:
    plan = flow_plan.plan_rows()
    before = flow_plan.grounded(company, LATE)
    flow_plan.pin(LATE)

    counts = flow_plan.signals(company)
    tasks = flow_plan.signal_tasks(company)
    flow_plan.check(
        out,
        counts["opened"] <= len(tasks),
        f"{counts['opened']} opened for {len(tasks)} tasks",
    )
    same_day = 0
    for row in plan:
        need_by = date.fromisoformat(row["need_by"])
        task = next(
            (t for t in tasks if t["case_key"] == f"need_at_risk:{row['order_no']}"),
            None,
        )
        if need_by >= LATE:
            flow_plan.check(
                out,
                task is None,
                f"{row['order_no']} is needed on {need_by}, after {LATE}, and has a task",
            )
            continue
        if not flow_plan.check(
            out,
            task is not None,
            f"{row['order_no']} needs its material by {need_by}: no task",
        ):
            continue
        lines = task["payload"]["lines"]
        flow_plan.check(
            out,
            {ln["need_by"] for ln in lines} == {row["need_by"]},
            f"{row['order_no']}: the task names {sorted({ln['need_by'] for ln in lines})}, the plan {row['need_by']}",
        )
        for item, qty in flow_plan.shortfall_of(row["order_no"]).items():
            found = next((ln for ln in lines if ln["item_code"] == item), None)
            flow_plan.check(
                out,
                found is not None,
                f"{row['order_no']}: {item} is short but the task does not say so",
            )
            if found is not None:
                flow_plan.check(
                    out,
                    found["short"] == qty or found["at_risk"] == qty,
                    f"{row['order_no']}: {item} is {found['short']} short and {found['at_risk']} at risk, "
                    f"the truth says {qty}",
                )
        flow_plan.check(
            out,
            row["order_no"] in task["title"]
            and task["payload"]["order"] == row["order_no"],
            f"the task does not name {row['order_no']}",
        )
        same_day += 1

    planner = company.login("planner")
    for task in tasks:
        if task["payload"]["signal"] == "below_level":
            flow_plan.check(
                out,
                int(task["assignee"]) == company.login("buyer"),
                f"a restock level ({task['case_key']}) was not given to the buyer",
            )
        else:
            flow_plan.check(
                out,
                int(task["assignee"]) == planner,
                f"a plan signal ({task['case_key']}) was not given to the planner",
            )

    again = flow_plan.signals(company)
    flow_plan.check(
        out, again["opened"] == 0, f"a second sweep opened {again['opened']} more tasks"
    )
    after = flow_plan.grounded(company, LATE)
    flow_plan.check(
        out,
        after == before,
        f"the sweep changed what is asked for or set aside: {after} vs {before}",
    )

    out.metrics = {
        "plan orders": len(plan),
        "orders past their need date": same_day,
        "signal tasks": len(tasks),
        "requests / order lines / reserved": f"{before['requests']} / {before['order_lines']} / {before['set_aside']}",
    }
    out.notes.append(
        "The late-order trigger shares this detector and task path; driving an order that feeds a material request to a "
        "real PO needs the award flow, so the tests carry that case (tests/test_agent_triggers.py)."
    )
