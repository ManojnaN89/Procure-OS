"""E207: none of the new tables leaks into another company, through the app's own readers.

Independence: the check is structural and by content. Company A runs the whole ERP -> MRP path, so its seven new tables
hold rows with known numbers (a sync run, a bill of materials, an MRP run number). Company B is built from the same
masters and history but never synced: every one of the seven tables must be empty in B, and each of the app's readers,
called with B's session, must return nothing (or raise "there is no such ...") for A's records.

The readers are the services the screens use: `erp_sync.connections`, `erp_sync.list_runs`, `erp_sync.run_detail`,
`mrp_service.runs`, `mrp_service.run_detail`, `mrp_service.boms`, `mrp_service.item_view` and `plan_tracker.lines`. A's
own reads are checked too, so an always-empty reader cannot pass the eval.
"""

from typing import Any

import flow_mrp
import lib
from lib import Outcome
from sqlalchemy import text

from p2p.formulas.calendar import business_now

ID = "E207"
TITLE = "Every new table stays in its company: B's own readers see none of A's bills, syncs or MRP runs"
REQUIREMENT = (
    "Rule 6 (tenant safety), new tables bom, bom_line, erp_connection, erp_sync_run, erp_sync_record, mrp_run, "
    "mrp_line: one database per company; the app's readers on company B return none of company A's rows"
)
PREFIX = "e207"
TABLES = ("bom", "bom_line", "erp_connection", "erp_sync_run", "erp_sync_record", "mrp_run", "mrp_line")


def run(ctx: Any) -> Outcome:
    out = Outcome(True)
    why = flow_mrp.missing_erp()
    if why:
        return flow_mrp.skip(out, why)
    from p2p.erp import sync as erp_sync
    from p2p.mrp import service as mrp_service
    from p2p.platform import plan_tracker
    from p2p.platform.sod import user

    a = lib.build_world("e207a")
    b = lib.build_world("e207b")
    try:
        # ---- company A: the sync and the run, so there is something to leak -----------------------------------
        connection = erp_sync.ensure_connection(
            a.db, user(a.logins["Admin"]), dataset=lib.DATASET, exported_at=business_now()
        )
        sync_run = erp_sync.sync(a.db, user(a.logins["Admin"]), connection_id=connection)
        mrp_run = mrp_service.run(a.db, user(a.logins["Admin"]), today=lib.TODAY)
        a_counts = {table: _count(a.db, table) for table in TABLES}
        flow_mrp.check(out, all(n > 0 for n in a_counts.values()),
                       f"company A does not hold every new table: {a_counts}")  # fmt: skip
        a_row = (a.slug, int(sync_run["run_id"]), str(mrp_run["no"]))
        a_boms = {str(r["parent_item_code"]) for r in mrp_service.boms(a.db)}
        flow_mrp.check(out, len(a_boms) >= 5, f"company A's readers find {sorted(a_boms)} bills, the dataset has 5 parents")

        # ---- company B: the same masters, never synced ---------------------------------------------------------
        b_counts = {table: _count(b.db, table) for table in TABLES}
        flow_mrp.check(out, all(n == 0 for n in b_counts.values()),
                       f"company B holds rows of the new tables without ever syncing: {b_counts}")  # fmt: skip

        # ---- the readers, on B's session, never return A's records ---------------------------------------------
        readers: dict[str, Any] = {
            "erp connections": erp_sync.connections(b.db),
            "erp runs": erp_sync.list_runs(b.db),
            "mrp runs": mrp_service.runs(b.db),
            "bills of materials": mrp_service.boms(b.db),
            "plan-to-RFQ rows": plan_tracker.lines(b.db),
        }
        for name, found in readers.items():
            flow_mrp.check(out, found == [], f"company B's {name} reader returned {found}")

        item = mrp_service.item_view(b.db, "PMP-100")
        flow_mrp.check(
            out,
            item is None or item.get("bom") is None,
            f"company B's item view of PMP-100 carries a bill of materials: {item}",
        )
        for name, call in (
            ("erp run detail", lambda: erp_sync.run_detail(b.db, a_row[1])),
            ("mrp run detail", lambda: mrp_service.run_detail(b.db, a_row[2])),
        ):
            try:
                found = call()
            except Exception as exc:  # noqa: BLE001 - a refusal in plain words is the expected answer
                flow_mrp.check(out, "there is no" in str(exc).lower() or "no such" in str(exc).lower()
                               or "does not exist" in str(exc).lower(),
                               f"company B's {name} refused A's record with an unexpected error: {exc}")  # fmt: skip
            else:
                flow_mrp.check(out, False, f"company B's {name} returned company A's record: {found}")

        # ---- and A's own reads still find A's rows -------------------------------------------------------------
        flow_mrp.check(out, len(erp_sync.connections(a.db)) == 1, "company A cannot read its own ERP connection")
        flow_mrp.check(out, len(erp_sync.list_runs(a.db)) == 1, "company A cannot read its own sync run")
        flow_mrp.check(out, len(mrp_service.runs(a.db)) == 1, "company A cannot read its own MRP run")
        flow_mrp.check(out, mrp_service.run_detail(a.db, a_row[2])["no"] == a_row[2], "A cannot read its own run detail")
        flow_mrp.check(out, len(plan_tracker.lines(a.db)) == 2, "company A's tracker should have the two ERP plan lines")

        out.metrics = {
            "company A": a.slug,
            "company B": b.slug,
            "A rows": a_counts,
            "B rows": b_counts,
            "A run": a_row[2],
            "A sync run": a_row[1],
        }
        out.notes.append(
            "Company A is the evals' own build of the dataset (`lib.build_world`) plus the real sync and MRP services; "
            "company B is the same build without either, so every new table is empty there by construction as well as "
            "by the readers."
        )
    finally:
        a.db.close()
        b.db.close()
        from p2p.platform import routing, tenants

        routing.clear_engine_cache()
        tenants.drop_tenant(a.slug)
        tenants.drop_tenant(b.slug)
    return out


def _count(db: Any, table: str) -> int:
    return int(db.execute(text(f"select count(*) from {table}")).scalar_one())  # noqa: S608 - a fixed table name
