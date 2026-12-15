"""Reconcile actionable inbox tasks against the records that own their work."""

from datetime import datetime, time, timedelta

from sqlalchemy import text
from sqlalchemy.orm import Session

from p2p.formulas.calendar import IST, business_now
from p2p.platform import audit, notifications, routing, tasks, worker
from p2p.platform.sod import Actor

JOB = "stale_tasks"

# Each predicate checks the current subject, including the decision or version when the task names it.
_FINISHED = """
    select t.id, case
        when t.kind in ('award_approval', 'rfq_award') and
          (q.status in ('awarded', 'cancelled') or d.status <> 'waiting'
            or (t.kind = 'award_approval' and q.status <> 'award_proposed')
            or (t.kind = 'rfq_award' and exists (
                select 1 from audit_event a where a.entity = 'rfq' and a.entity_id = q.no and a.at >= t.created_at
                  and (a.action in ('award.approve', 'award.withdraw', 'award.reject', 'award.stale')
                       or a.action = 'rfq.award' and a.after->>'complete' = 'true')
            ))) then
            'The quotation award was decided or reopened.'
        when t.kind = 'po_short_close' and
          (p.status in ('closed', 'short_closed', 'cancelled') or sc.status <> 'waiting') then
            'The order balance was closed or the short-close request ended.'
        when t.kind = 'invoice_authorise' and
          (i.status <> 'awaiting_authorisation' or i.authorised_at is not null) then
            'The bill has moved past authorisation.'
        when t.kind = 'emergency_request' and (er.status in ('cancelled', 'rejected', 'closed')
          or not exists (select 1 from request_line el where el.request_no = er.no and el.status in ('open', 'sourcing'))) then
            'The emergency request was bought, cancelled or turned down.'
        when t.kind in ('unpriced_shortage', 'shortage_dropped') and sm.status <> 'open' then
            'The material request is no longer open.'
        when t.kind = 'planning_signal' and mr.status = 'superseded' then
            'A newer planning run superseded this run.'
        when t.kind = 'autopilot_stop' and (
          (p.no is not null and (p.status in ('cancelled', 'closed', 'short_closed')
             or p.version::text <> t.payload#>>'{subject,version}'
             or coalesce(t.step, t.payload->>'action') in ('po.approve', 'po.release', 'po.issue') and p.status in ('approved', 'sent', 'acknowledged',
                 'part_received', 'received')
             or coalesce(t.step, t.payload->>'action') = 'po.send' and p.status in ('sent', 'acknowledged', 'part_received', 'received')))
          or (r.no is not null and ((coalesce(t.step, t.payload->>'action') = 'request.approve' and r.status not in ('draft', 'submitted'))
             or r.status in ('cancelled', 'rejected', 'closed')))
          or (q.no is not null and (q.status in ('awarded', 'cancelled')
             or coalesce(t.step, t.payload->>'action') = 'rfq.send' and q.status <> 'draft'))
          or (mr.no is not null and
              (mr.status in ('superseded', 'released') or t.step = 'mrp.run' and mr.status = 'done'))
          or (stock.no is not null and stock.status <> 'proposed')
          or (dl.id is not null and dl.status not in ('held', 'pending')
              and not coalesce((t.payload->>'grouped_demand_task')::boolean, false))
          or (coalesce((t.payload->>'grouped_demand_task')::boolean, false)
              and exists (select 1 from autopilot_demand_line where task_id = t.id)
              and not exists (select 1 from autopilot_demand_line where task_id = t.id and status = 'held'))
        ) then 'The work Autopilot stopped on has moved on.'
        end as reason
    from task t
    left join rfq q on q.no = coalesce(t.payload->>'rfq_no',
            case when t.payload#>>'{subject,type}' = 'rfq' then t.payload#>>'{subject,ref}' end)
    left join award_decision d on d.rfq_no = q.no and d.id::text = t.payload->>'decision_id'
    left join po p on p.no = coalesce(t.payload->>'po_no',
            case when t.payload#>>'{subject,type}' = 'po' then t.payload#>>'{subject,ref}' end)
    left join po_short_close sc on sc.po_no = p.no and sc.id::text = t.payload->>'short_close_id'
    left join invoice i on i.no = t.payload->>'invoice_no'
    left join request r on t.payload#>>'{subject,type}' = 'request' and r.no = t.payload#>>'{subject,ref}'
    left join lateral (
        select min(req.mrp_run_id) as run_id from material_request_line line
        left join material_requirement req on req.id = line.requirement_id
        where t.kind = 'planning_signal' and t.payload->>'mrp_run_id' is null
          and line.mr_no = t.payload->>'mr_no' and line.status <> 'cancelled'
        having count(*) = count(req.mrp_run_id) and count(distinct req.mrp_run_id) = 1
    ) signal on true
    left join mrp_run mr on (t.kind = 'planning_signal' and
        (mr.id::text = t.payload->>'mrp_run_id' or mr.no = coalesce(t.payload->>'run_no', t.payload->>'ref')
            or mr.id = signal.run_id))
        or (t.payload#>>'{subject,type}' = 'mrp_run' and mr.no = t.payload#>>'{subject,ref}')
    left join request er on t.kind = 'emergency_request' and er.no = t.payload->>'request_no'
    left join material_request sm on t.kind in ('unpriced_shortage', 'shortage_dropped') and sm.no = t.payload->>'mr_no'
    left join stock_check stock on t.payload#>>'{subject,type}' = 'stock_check' and stock.no = t.payload#>>'{subject,ref}'
    left join autopilot_demand_line dl on t.payload#>>'{subject,type}' = 'autopilot_demand_line'
        and dl.id::text = t.payload#>>'{subject,ref}'
    where t.status in ('open', 'overdue') and t.kind in
        ('award_approval', 'rfq_award', 'po_short_close', 'invoice_authorise', 'planning_signal', 'autopilot_stop',
         'emergency_request', 'unpriced_shortage', 'shortage_dropped')
      and (cast(:subject_type as text) is null
        or (t.payload#>>'{subject,type}' = :subject_type and t.payload#>>'{subject,ref}' = :ref)
        or (:subject_type = 'mrp_run' and t.kind = 'planning_signal' and mr.no = :ref))
"""


def reconcile(
    db: Session,
    actor: Actor = audit.SYSTEM,
    *,
    subject_type: str | None = None,
    ref: str | None = None,
    now: datetime | None = None,
) -> int:
    finished = db.execute(
        text("select id, reason from (" + _FINISHED + ") finished where reason is not null"),  # noqa: S608
        {"subject_type": subject_type, "ref": ref},
    ).all()
    return sum(
        tasks.complete_task(db, int(task_id), None, actor=actor, reason=str(reason), now=now, commit=False)
        for task_id, reason in finished
    )


def schedule(tenant: str) -> None:
    worker.enqueue_unique(tenant, JOB, {}, business_now())


@worker.register(JOB)
def _daily(ctx: worker.JobContext) -> None:
    with Session(routing.engine_for(ctx.tenant)) as db:
        reconcile(db, now=ctx.now)
        notifications.resolve_legacy_stops(db, ctx.now)
        db.commit()
    tomorrow = ctx.now.astimezone(IST).date() + timedelta(days=1)
    worker.enqueue_unique(ctx.tenant, JOB, {}, datetime.combine(tomorrow, time(6), IST), exclude_id=ctx.id)
