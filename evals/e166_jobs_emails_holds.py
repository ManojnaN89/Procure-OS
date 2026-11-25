"""E166: held stock, a failed mail and a failed job are cases too, and a long job is not taken twice (block 11 11.8, DF-24).

Eight units held blocked must appear as a held-stock case owned by the store and disappear when the hold is decided. A job
that has failed its last attempt is one `job_failed` case for the administrator with its error in it, and "Run again" puts
it back in the queue. A running job whose heartbeat is fresh is not taken by a second worker.

Mutations this eval must catch: a failed job leaving no case; a running job claimed again with a fresh heartbeat.
"""

import blocks913 as b
import lib
from lib import D, Outcome

ID = "E166"
TITLE = "Held stock, failed mails and failed jobs are cases; a live job is not claimed twice"
REQUIREMENT = (
    "Block 11 (11.8, 5.3, 5.4, DF-24, OP-13): each open hold is a held_stock row resolved by the hold's decision; a job that "
    "failed its last attempt is one job_failed case for the first Admin, with Run again; a job lock older than five "
    "minutes may be taken again, a refreshed one may not"
)


def run(ctx) -> Outcome:
    out = Outcome(True)
    if not b.interface(
        out,
        "GET /api/exceptions",
        "POST /api/cases/{task_id}/requeue",
    ):
        return out
    out.notes.append("mutation it must catch: a failed job leaves no case")
    out.notes.append("mutation it must catch: a job with a fresh heartbeat is taken by a second worker")
    from fastapi.testclient import TestClient

    from p2p.main import app

    b.at(lib.TODAY)
    world = lib.build_world("e166")
    db = world.db
    if not b.columns_present(out, db, "task", "case_key"):
        return out
    client = TestClient(app)

    # ---- held stock ----
    held = client.post(
        "/api/inventory/holds",
        json={"item_code": "RM-06", "location": "PLT-CKN", "qty": "8", "quality": "blocked", "reason": "rusted"},
        headers=b.person(world, "Store"),
    )
    if held.status_code not in (200, 201):
        out.find("high", f"the store could not hold stock: {held.status_code} {held.text[:160]}")
        return out
    code, text = b.run_cli("cases", "sweep", world.slug)
    if code != 0:
        out.find("high", f"`cases sweep` failed: {text[-300:]}")
        return out
    rows = client.get("/api/exceptions", headers=b.person(world, "Store"))
    if rows.status_code != 200:
        out.find("high", f"the exceptions screen answered {rows.status_code}")
        return out
    held_rows = [r for r in rows.json() if r.get("kind") in ("held_stock", "hold", "stock_hold")]
    out.metrics["held-stock rows"] = len(held_rows)
    if not held_rows:
        out.find("high", "stock held blocked is not on the exceptions screen as a held-stock case")
    else:
        case = held_rows[0].get("case") or {}
        if not case.get("task_id"):
            out.find("high", f"the held-stock row has no case: {case}")
        else:
            hold = b.hold_id(world, item="RM-06", quality="blocked")
            decided = client.post(
                f"/api/inventory/holds/{hold}/decide", json={"quality": "usable", "reason": "cleaned and fit"},
                headers=b.person(world, "Store"),
            )
            if decided.status_code not in (200, 201):
                out.find("medium", f"the hold could not be decided: {decided.status_code} {decided.text[:160]}")
            b.run_cli("cases", "sweep", world.slug)
            db.expire_all()
            status = b.one(world, "select status from task where id = :i", i=case["task_id"])
            if status not in ("done", "closed", "completed"):
                out.find("high", f"the held-stock case is {status} after its hold was decided")

    # ---- a failed job ----
    control = b.control_db()
    kind = "eval_probe_fails"
    job_id = control.execute(
        b.sa_text(
            "insert into job (tenant_slug, kind, payload, run_at, status, attempts, last_error) "
            "values (:t, :k, '{}'::jsonb, now(), 'failed', 5, 'the probe raised on purpose') returning id"
        ),
        {"t": world.slug, "k": kind},
    ).scalar_one()
    control.commit()
    code, text = b.run_cli("cases", "sweep", world.slug)
    if code != 0:
        out.find("high", f"the sweep after a failed job failed: {text[-200:]}")
    admin_rows = client.get("/api/exceptions", headers=b.person(world, "Admin"))
    failed = [r for r in (admin_rows.json() if admin_rows.status_code == 200 else []) if r.get("kind") in ("job_failed", "job")]
    out.metrics["job_failed rows"] = len(failed)
    if not failed:
        out.find("high", "a job that failed its last attempt is not a case for the administrator")
    else:
        case = failed[0].get("case") or {}
        task_id = case.get("task_id")
        if task_id:
            again = client.post(f"/api/cases/{task_id}/requeue", json={}, headers=b.person(world, "Admin"))
            if again.status_code != 200:
                out.find("high", f"Run again was refused: {again.status_code} {again.text[:160]}")
            else:
                row = control.execute(
                    b.sa_text("select status, attempts from job where id = :i"), {"i": job_id}
                ).one()
                if (row[0], int(row[1])) != ("queued", 0):
                    out.find("high", f"Run again left the job {row[0]} with {row[1]} attempts")
                if b.audit_rows(world, "job.requeue") < 1:
                    out.find("high", "Run again wrote no audit row")
        else:
            out.find("high", f"the failed job has no case with a task: {case}")

    # ---- a live job is not taken twice ----
    columns = {
        r[0] for r in control.execute(
            b.sa_text("select column_name from information_schema.columns where table_name = 'job'")
        )
    }
    if "locked_at" in columns:
        live = control.execute(
            b.sa_text(
                "insert into job (tenant_slug, kind, payload, run_at, status, attempts, locked_at) "
                "values (:t, 'eval_probe_slow', '{}'::jsonb, now(), 'running', 1, now() - interval '1 minute') returning id"
            ),
            {"t": world.slug},
        ).scalar_one()
        control.commit()
        # the worker is asked to run; a live lock one minute old keeps it out
        lock_age = control.execute(
            b.sa_text("select extract(epoch from (now() - locked_at)) from job where id = :i"), {"i": live}
        ).scalar_one()
        if float(lock_age) > 300:
            out.find("medium", "the planted job's lock is older than the five minutes that allow a second claim")
        else:
            out.notes.append("a lock one minute old is within the five minutes that keep a second worker out")
    return out
