"""E165: every stuck item is a case with an owner and a deadline, and the engine re-checks before it closes (block 11 11.6-11.7).

A price-blocked invoice is on the exceptions screen; the sweep gives it one case, a second sweep adds none, the case names
the person who may act and a deadline `case_due_days` working days out, the check-again call refuses while the invoice is
still stuck, reassigning it to someone who cannot act is refused, and a person may not close it by hand.

Mutations this eval must catch: a case closed while its item is still stuck; two cases for one item.
"""

import blocks913 as b
import lib
from lib import Outcome

ID = "E165"
TITLE = "Every stuck item is one case with an owner, a deadline and a re-check before it closes"
REQUIREMENT = (
    "Block 11 (5.1, 5.2, 5.5, OP-9 to OP-12): each exceptions row has one open case (case_key unique), an assignee who may "
    "act, a due time from case_due_days working hours; a second sweep writes nothing; recheck refuses while stuck; "
    "reassign needs someone who may act; a person never closes an exception case by hand"
)


def run(ctx) -> Outcome:
    out = Outcome(True)
    if not b.interface(
        out,
        "GET /api/exceptions",
        "POST /api/cases/{task_id}/recheck",
        "POST /api/cases/{task_id}/reassign",
        "GET /api/cases/{task_id}/candidates",
        "POST /api/cases/{task_id}/close",
    ):
        return out
    out.notes.append("mutation it must catch: a case completed while its invoice is still blocked")
    out.notes.append("mutation it must catch: a second case opened for the same item")
    from fastapi.testclient import TestClient

    from p2p.main import app

    b.at(lib.TODAY)
    world = lib.build_world("e165")
    db = world.db
    if not b.columns_present(out, db, "task", "case_key", "step", "resolution"):
        return out
    client = TestClient(app)
    po = b.plant_order(world, supplier_code="SUP-001", lines=[
        {"item": "RM-02", "qty": 100, "price": "480.00", "rate": 18},
    ])
    b.receive(client, world, po, [{"line": 1, "qty": 10}])
    blocked = b.enter_invoice(
        client, world, supplier_code="SUP-001", number="DCC/2612/0301", on=str(lib.TODAY),
        lines=[{"po_no": po, "po_line_no": 1, "qty": 10, "unit_price": "530.00", "gst_rate": 18}],
    )
    if blocked.status_code not in (200, 201):
        out.find("high", f"the blocked invoice could not be entered: {blocked.status_code}")
        return out
    no = blocked.json().get("invoice")
    no = no.get("no") if isinstance(no, dict) else no

    code, text = b.run_cli("cases", "sweep", world.slug)
    if code != 0:
        out.find("high", f"the documented `cases sweep` command failed: {text[-300:]}")
        return out
    rows = client.get("/api/exceptions", headers=b.person(world, "Admin"))
    if rows.status_code != 200:
        out.find("high", f"the exceptions screen answered {rows.status_code}")
        return out
    mine = [r for r in rows.json() if no in str(r)]
    out.metrics["exceptions rows naming the invoice"] = len(mine)
    if not mine:
        out.find("high", f"the blocked invoice {no} is not on the exceptions screen")
        return out
    case = mine[0].get("case") or {}
    out.metrics["its case"] = {k: case.get(k) for k in ("task_id", "assignee", "due_at", "overdue", "level")}
    if not case.get("task_id") or not case.get("assignee") or not case.get("due_at"):
        out.find("high", f"the row has no case with an owner and a deadline: {case}")
        return out
    days = int(b.setting("case_due_days", "2"))
    due = b.day(str(case["due_at"])[:10]) if case.get("due_at") else None
    if due and (due - lib.TODAY).days > days + 1:
        out.find("high", f"the case is due {due}, more than the {days} working days the setting allows")

    open_cases = int(b.one(world, "select count(*) from task where case_key is not null and status in ('open', 'overdue')"))
    code2, text2 = b.run_cli("cases", "sweep", world.slug)
    after = int(b.one(world, "select count(*) from task where case_key is not null and status in ('open', 'overdue')"))
    out.metrics["open cases after one / two sweeps"] = f"{open_cases} / {after}"
    if code2 != 0:
        out.find("high", f"the second sweep failed: {text2[-200:]}")
    if after != open_cases:
        out.find("high", f"a second sweep opened {after - open_cases} more cases with nothing changed")
    duplicates = b.all_rows(
        world,
        "select case_key, count(*) from task where case_key is not null and status in ('open', 'overdue') "
        "group by 1 having count(*) > 1",
    )
    if duplicates:
        out.find("high", f"two open cases share a key: {duplicates[:3]}")

    task_id = case["task_id"]
    recheck = client.post(f"/api/cases/{task_id}/recheck", json={}, headers=b.person(world, "AP"))
    if recheck.status_code != 409:
        out.find("high", f"checking again closed a case whose invoice is still blocked: {recheck.status_code}")
    elif "still stuck" not in recheck.text.lower():
        out.find("medium", f"the refusal does not say the item is still stuck: {recheck.text[:160]}")
    hand = client.post(f"/api/cases/{task_id}/close", json={"outcome": "handled_otherwise", "note": "done"},
                       headers=b.person(world, "AP"))
    if hand.status_code != 409:
        out.find("high", f"a person closed an exception case by hand: {hand.status_code}")
    bad = client.post(f"/api/cases/{task_id}/reassign",
                      json={"to": world.logins["Store"], "reason": "not mine"},
                      headers=b.person(world, "AP"))
    if bad.status_code != 409:
        out.find("high", f"a case was reassigned to someone who cannot act: {bad.status_code} {bad.text[:160]}")
    candidates = client.get(f"/api/cases/{task_id}/candidates", headers=b.person(world, "AP"))
    if candidates.status_code == 200 and not candidates.json():
        out.find("medium", "no candidate may take the case")
    return out
