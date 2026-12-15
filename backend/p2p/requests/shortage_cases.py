"""Cases for the buyer when demand that must be bought would otherwise wait with nobody told.

Three things used to end in silence: an emergency request (a stopped line) that is only a draft until someone looks, a
shortage the store check left out because its item has no price, and a shortage whose store check was replaced by nothing.
Each is one open task of kind `emergency_request`, `unpriced_shortage` or `shortage_dropped` (owner: the first buyer, due
in working hours, escalated to the owner's manager), shown on the Exceptions screen through `platform/exceptions.py`.
The task closes by itself when the work it asks for is done (`platform/task_lifecycle.py`, or the explicit closes below).
"""

from sqlalchemy.orm import Session

from p2p.formulas.words import count
from p2p.platform import audit, settings, tasks
from p2p.requests import demand_cases

EMERGENCY = "emergency_request"
UNPRICED = "unpriced_shortage"
DROPPED = "shortage_dropped"
KINDS = (EMERGENCY, UNPRICED, DROPPED)
# the permission of whoever acts, and the next step in words (the Exceptions screen shows both)
NEXT: dict[str, tuple[str, str]] = {
    EMERGENCY: ("rfq.create", "Get the request approved and buy it now: the emergency route asks the purchase manager"),
    UNPRICED: ("rfq.create", "Raise the purchase request from Shortages and get a quotation for the item"),
    DROPPED: (
        "rfq.create",
        "Open the material request and check the stock again: its shortage has no check or request",
    ),
}
HOURS = {  # company settings: working hours until the task is due
    EMERGENCY: ("emergency_task_hours", "4"),
    UNPRICED: ("shortage_task_hours", "16"),
    DROPPED: ("shortage_task_hours", "16"),
}


def _open(
    db: Session, tenant: str, kind: str, title: str, subject: dict[str, str], ref: str, link: str, case_key: str
) -> int:
    login = demand_cases.buyer_login(db, tenant, [])
    key, default = HOURS[kind]
    return tasks.create_task(
        db, tenant, kind=kind, title=title[:200], assignee=login, sla_hours=settings.number(db, key, default),
        escalation_chain=demand_cases.chain(db, tenant, login), case_key=case_key,
        payload={**subject, "ref": ref, "link": link, "next_step": NEXT[kind][1]}, email_note=NEXT[kind][1],
    )  # fmt: skip


def emergency_request(db: Session, tenant: str, request_no: str, *, reason: str | None) -> int:
    """The buyer's task for a purchase request marked emergency (a stopped line). Commits."""
    why = f": {reason}" if reason else ""
    return _open(
        db, tenant, EMERGENCY, f"Emergency request {request_no}{why}", {"request_no": request_no}, request_no,
        f"#/requisitions/{request_no}", f"{EMERGENCY}:{request_no}",
    )  # fmt: skip


def unpriced_shortage(db: Session, tenant: str, mr_no: str, item_codes: list[str]) -> list[int]:
    """One task per item that is short on a material request and has no price to estimate a purchase request with."""
    return [
        _open(
            db, tenant, UNPRICED, f"{item} is short for {mr_no} and has no price: no request was raised",
            {"mr_no": mr_no, "item_code": item}, f"{mr_no}/{item}", "#/shortages", f"{UNPRICED}:{mr_no}:{item}",
        )
        for item in sorted(set(item_codes))
    ]  # fmt: skip


def dropped(db: Session, tenant: str, mr_no: str, item_codes: list[str], *, need_by: str | None = None) -> int:
    """A store check was replaced by no other and it had shortages: nobody would be told they are still short."""
    when = f", needed by {need_by}" if need_by else ""
    return _open(
        db, tenant, DROPPED, f"{count(len(set(item_codes)), 'item')} short on {mr_no}{when}, with no stock check open",
        {"mr_no": mr_no}, mr_no, f"#/requisitions/{mr_no}?kind=material", f"{DROPPED}:{mr_no}",
    )  # fmt: skip


def close(db: Session, kind: str, subject: dict[str, str], why: str) -> int:
    """Close the open tasks of this kind for the subject, in the caller's transaction."""
    return tasks.close(db, kind, subject, audit.SYSTEM, why)
