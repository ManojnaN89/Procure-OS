"""Store and read advisory MRP messages in their original order."""

from typing import Any

from sqlalchemy import text
from sqlalchemy.orm import Session

from p2p.formulas.mrp import quantity
from p2p.platform.sod import Actor


def store(db: Session, run_id: int, location: str, items: list[dict[str, Any]]) -> None:
    if items:
        db.execute(
            text("""
            insert into mrp_exception (
                run_id, line_no, item_code, location, source_ref, kind, qty, uom, current_due_on,
                target_due_on, firm, inside_fence, policy_revision
            ) values (
                :run_id, :line_no, :item_code, :location, :source_ref, :kind, :qty, :uom, :current_due_on,
                :target_due_on, :firm, :inside_fence, :policy_revision
            )
            """),
            [{**row, "run_id": run_id, "location": location} for row in items],
        )


def count_for(db: Session, run_id: int) -> int:
    return int(db.execute(text("select count(*) from mrp_exception where run_id = :id"), {"id": run_id}).scalar_one())


def list_for_run(db: Session, actor: Actor, run_no: str) -> list[dict[str, Any]]:
    from p2p.mrp import service

    head = service.run_header(db, run_no, actor, "mrp.run")
    rows = db.execute(
        text("""
        select id, line_no, item_code, location, source_ref, kind, qty, uom, current_due_on,
               target_due_on, firm, inside_fence, policy_revision
        from mrp_exception where run_id = :id order by id
        """),
        {"id": head["id"]},
    ).mappings()
    return [
        {
            **row,
            "run_no": run_no,
            "qty": str(quantity(row["qty"])),
            "current_due_on": row["current_due_on"].isoformat(),
            "target_due_on": row["target_due_on"].isoformat() if row["target_due_on"] else None,
        }
        for row in rows
    ]
