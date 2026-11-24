"""Confirming the stock checks a test (or a scenario) just proposed, the way a storekeeper would.

Since D-4 the store check proposes; nothing is set aside and no request is raised until a person confirms. Tests that
exercise the outcome (what is set aside, what is bought) confirm first through here, so they cover the proposal and the
confirmation together.
"""

from sqlalchemy.orm import Session

from p2p.platform import audit
from p2p.platform.sod import Actor
from p2p.requests import stock_check


def confirm_all(db: Session, actor: Actor = audit.SYSTEM, *, tenant: str | None = None) -> list[dict[str, object]]:
    """Confirm every proposal waiting, oldest first. Returns what each confirmation did."""
    done: list[dict[str, object]] = []
    for proposal in stock_check.pending(db):
        done.append(stock_check.confirm(db, actor, _id(db, str(proposal["no"])), tenant=tenant))
    return done


def _id(db: Session, no: str) -> int:
    from sqlalchemy import text

    return int(db.execute(text("select id from stock_check where no = :n"), {"n": no}).scalar_one())
