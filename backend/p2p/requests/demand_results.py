"""Read the documents and current routing for one ERP upload."""

from typing import Any

from sqlalchemy import text
from sqlalchemy.orm import Session

from p2p.formulas.calendar import business_today
from p2p.invoices import track
from p2p.platform import decision_followup
from p2p.requests import demand_list


def _requirements(db: Session, import_id: int) -> list[int]:
    return list(
        db.execute(
            text("""
        select q.id
        from material_requirement q
        where q.import_id = :id or exists (
            select 1 from demand_change c where c.import_id = :id and (
                c.requirement_id = q.id
                or (c.kind = 'production_order' and q.source_kind = 'production_order' and c.doc_no = q.source_doc_no)
                or (c.kind = 'joiner_plan' and q.source_kind = 'joiner' and c.doc_no = q.source_doc_no)
            )
        )
        """),
            {"id": import_id},
        ).scalars()
    )


def documents(db: Session, import_id: int, user_id: int) -> dict[str, Any]:
    params = {"id": import_id, "requirements": _requirements(db, import_id)}
    orders = (
        db.execute(
            text("""
        select p.order_no from production_order p
        where p.import_id = :id
          or p.id in (select production_order_id from material_requirement where id = any(:requirements))
          or exists (select 1 from demand_change c where c.import_id = :id
                     and c.kind = 'production_order' and c.doc_no = p.order_no)
        order by p.order_no
        """),
            params,
        )
        .scalars()
        .all()
    )
    material = db.execute(
        text("""
        select distinct m.mr_no, c.no as stock_check
        from material_request_line m
        left join stock_check c on c.mr_no = m.mr_no and c.status = 'proposed'
        where m.requirement_id = any(:requirements) order by m.mr_no, c.no
        """),
        params,
    ).mappings()
    decisions = db.execute(
        text("""
        select distinct d.source_ref, d.status, d.disposition, owner.display_name as owner, stop.reason_text as reason
        from material_requirement q
        join autopilot_demand_link l on l.document_type = 'requirement' and l.role = 'origin'
          and l.document_ref = cast(q.id as text)
        join autopilot_demand_line d on d.id = l.demand_id
        left join task t on t.id = d.task_id
        left join user_profile owner on owner.user_id = t.assignee
        left join lateral (
            select reason_text from autopilot_log a
            where a.decision = 'stop' and a.task_id is not distinct from d.task_id
              and ((a.subject_type = 'autopilot_demand_line' and a.subject_ref = cast(d.id as text))
                   or (a.subject_type = 'request' and d.task_id is not null))
            order by a.id desc limit 1
        ) stop on d.status = 'held'
        where q.id = any(:requirements) order by d.source_ref, d.status, d.disposition
        """),
        params,
    ).mappings()
    requests = (
        db.execute(
            text("""
        select distinct q.source_doc_no as source_ref, r.no
        from material_requirement q
        join lateral (
            select b.request_no as no from material_request_buy b
            join material_request_line m on m.id = b.mr_line_id where m.requirement_id = q.id
            union
            select purchase.document_ref from autopilot_demand_link origin
            join autopilot_demand_link purchase on purchase.demand_id = origin.demand_id
              and purchase.document_type = 'request'
            where origin.document_type = 'requirement' and origin.role = 'origin'
              and origin.document_ref = cast(q.id as text)
        ) refs on true
        join request r on r.no = refs.no
        where q.id = any(:requirements) order by q.source_doc_no, r.no
        """),
            params,
        )
        .mappings()
        .all()
    )
    reader = track.Reader(db, user_id)
    destinations = {
        no: decision_followup.request_next(db, no, reader) for no in dict.fromkeys(r["no"] for r in requests)
    }
    return {
        "production_orders": list(orders),
        "materials": [dict(row) for row in material],
        "requests": [
            {**destinations[row["no"]], "source_ref": row["source_ref"], "owner": destinations[row["no"]]["next_owner"]}
            for row in requests
        ],
        "autopilot": [dict(row) for row in decisions],
        "autopilot_enabled": demand_list.is_enabled(db, business_today()),
    }
