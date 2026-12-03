"""The receiving handoff shown on the receipt and in its activity."""

from sqlalchemy.orm import Session

from p2p.platform.rows import rows

RECEIVE_GOODS = "Receive goods"


def for_receipt(db: Session, no: str, status: str, inspection: str | None) -> tuple[str, str, str | None]:
    if status == "reversed":
        return "", "Receipt reversed", None
    if inspection in {"pending", "quarantine"}:
        return "Quality team", "Inspect the goods", None
    waiting = rows(
        db,
        "select coalesce(t.assignee::text, p.buyer) as owner from receipt_excess e "
        "join po p on p.no = e.po_no left join task t on t.id = e.task_id and t.status in ('open', 'overdue') "
        "where e.gr_no = :n and e.status = 'waiting' order by e.id limit 1",
        n=no,
    )
    if waiting:
        return "Buyer", "Review the excess goods", waiting[0]["owner"]
    return "Accounts", "Record and match the invoice", None
