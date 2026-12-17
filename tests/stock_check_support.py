"""Confirming the stock checks a test (or a scenario) just proposed, the way a storekeeper would.

Since D-4 the store check proposes; nothing is set aside and no request is raised until a person confirms. Tests that
exercise the outcome (what is set aside, what is bought) confirm first through here, so they cover the proposal and the
confirmation together.
"""

from pathlib import Path
from shutil import copytree

from sqlalchemy.orm import Session

from p2p.platform import audit, demo
from p2p.platform.sod import Actor
from p2p.requests import stock_check


def copy_demo_with_login_domain(profile: demo.DemoCompany, dataset: Path, target: Path, slug: str) -> str:
    """Give a test tenant its own logins because the control database indexes email across tenants."""
    copytree(demo.ensure_dataset(dataset, profile), target)
    domain = profile.data["company"]["email_domain"]
    login_domain = f"{slug}.{domain}"
    people = target / "master" / "user.csv"
    copied = people.read_text(encoding="utf-8-sig")
    people.write_text(copied.replace(f"@{domain}", f"@{login_domain}"), encoding="utf-8")
    return login_domain


def confirm_all(db: Session, actor: Actor = audit.SYSTEM, *, tenant: str | None = None) -> list[dict[str, object]]:
    """Confirm every proposal waiting, oldest first, until nothing waits. A proposal whose figures moved meanwhile (the
    stock was taken by an earlier confirmation, or its material request was cancelled) is superseded and replaced; the
    fresh one is confirmed in its turn, as a storekeeper working the screen would. Returns what each confirmation did."""
    done: list[dict[str, object]] = []
    for _ in range(100):  # each round sets stock aside or replaces a proposal, so it settles
        waiting = stock_check.pending(db)
        if not waiting:
            break
        for proposal in waiting:
            try:
                done.append(stock_check.confirm(db, actor, _id(db, str(proposal["no"])), tenant=tenant))
            except stock_check.Stale:
                db.rollback()  # superseded: its replacement is in the next round
    return done


def _id(db: Session, no: str) -> int:
    from sqlalchemy import text

    return int(db.execute(text("select id from stock_check where no = :n"), {"n": no}).scalar_one())
