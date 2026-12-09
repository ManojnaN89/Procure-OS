"""Read fulfillment from the order lines behind a request, including split and shared orders."""

from collections.abc import Iterable
from dataclasses import dataclass
from datetime import date

from sqlalchemy import text
from sqlalchemy.orm import Session

TERMINAL = {"received", "closed"}


@dataclass(frozen=True)
class Progress:
    status: str
    due: date | None = None


def summarize(parts: Iterable[Progress]) -> Progress | None:
    rows = list(parts)
    statuses = {row.status for row in rows}
    if not statuses or statuses == {"unplaced"}:
        return None
    if statuses <= TERMINAL:
        return Progress("closed" if "closed" in statuses else "received")
    due = min((row.due for row in rows if row.due), default=None)
    if statuses & {"received", "part_received"}:
        return Progress("part_received", due)
    for status in ("sent", "acknowledged", "ordered"):
        if status in statuses:
            return Progress(status, due)
    return None


def shown_status(status: str, order: Progress | None, *, ordered_line: bool = False) -> str:
    """The one status a request shows on every screen (list, header, tracker): once it is approved, where its orders
    stand (sent, part received, closed ...); a request every line of which is on an order but with no order read yet
    is 'ordered'; any other status is its own."""
    if status not in ("approved", "closed"):
        return status
    if order:
        return order.status
    return "ordered" if status == "closed" and ordered_line else status


WORDS = {
    "draft": "Draft", "submitted": "Waiting for approval", "pending": "Waiting for approval", "returned": "Sent back",
    "rejected": "Rejected", "cancelled": "Cancelled", "approved": "Approved", "ordered": "Ordered", "sent": "Sent",
    "acknowledged": "Acknowledged", "part_received": "Part received", "received": "Received", "closed": "Closed",
}  # fmt: skip


def status_word(status: str, *, being_bought: bool = False) -> str:
    """The one word for a request's status (as `shown_status` gives it) on every screen: list, header and tracker.
    An approved request with a quotation request still open is 'Being bought', whatever its other lines have reached."""
    if being_bought:
        return "Being bought"
    return WORDS.get(status) or status.replace("_", " ").capitalize()


def being_bought(db: Session, numbers: list[str]) -> set[str]:
    """Which of the approved requests have a quotation request that is not yet awarded or cancelled."""
    if not numbers:
        return set()
    rows = db.execute(
        text(
            "select r.no from request r where r.no = any(:n) and r.status = 'approved' and exists ("
            "select 1 from rfq q where q.status in ('draft', 'sent', 'award_proposed') and (q.request_no = r.no or exists "
            "(select 1 from rfq_line l where l.rfq_no = q.no and l.request_no = r.no)))"
        ),
        {"n": numbers},
    )
    return {str(no) for (no,) in rows}


def ordered_requests(db: Session, numbers: list[str]) -> set[str]:
    """Which of the requests have a line that is on an order (the request stage 'order')."""
    if not numbers:
        return set()
    rows = db.execute(
        text("select distinct request_no from request_line where request_no = any(:n) and status = 'ordered'"),
        {"n": numbers},
    )
    return {str(no) for (no,) in rows}


def by_request(db: Session, numbers: list[str]) -> dict[str, dict[int, list[Progress]]]:
    """A row per order part, or an unplaced row for any open request line without an order."""
    if not numbers:
        return {}
    rows = db.execute(
        text("""
            with linked as (
                select s.request_no, s.request_line_no, p.po_no, p.line_no,
                    case when p.request_no = s.request_no or p.status in ('short_closed', 'closed', 'cancelled')
                        then p.status else s.status end as status
                from po_line_source s join po_line p on p.po_no = s.po_no and p.line_no = s.po_line_no
                where s.request_no = any(:numbers) and s.status <> 'cancelled'
                union all
                select p.request_no, p.request_line_no, p.po_no, p.line_no, p.status
                from po_line p where p.request_no = any(:numbers) and not exists (
                    select 1 from po_line_source s where s.po_no = p.po_no and s.po_line_no = p.line_no
                        and s.request_no = p.request_no and s.request_line_no = p.request_line_no
                )
            ), live as (
                select l.request_no, l.request_line_no,
                    case
                        when p.status = 'closed' or l.status in ('closed', 'short_closed') then 'closed'
                        when l.status in ('received', 'part_received') then l.status
                        when p.status in ('sent', 'acknowledged') then p.status
                        when p.status = 'received' then 'received'
                        when p.status = 'part_received' then 'sent'
                        else 'ordered'
                    end as status,
                    coalesce(pl.promised_date, pl.need_by) as due
                from linked l join po p on p.no = l.po_no
                join po_line pl on pl.po_no = l.po_no and pl.line_no = l.line_no
                where p.status <> 'cancelled' and l.status <> 'cancelled'
            )
            select r.request_no, r.line_no, coalesce(l.status, 'unplaced') as status, l.due
            from request_line r left join live l on l.request_no = r.request_no and l.request_line_no = r.line_no
            where r.request_no = any(:numbers) and r.status <> 'cancelled'
        """),
        {"numbers": numbers},
    )
    result: dict[str, dict[int, list[Progress]]] = {}
    for no, line, status, due in rows:
        due = due if status in {"sent", "acknowledged", "part_received"} else None
        result.setdefault(no, {}).setdefault(line, []).append(Progress(status, due))
    return result
