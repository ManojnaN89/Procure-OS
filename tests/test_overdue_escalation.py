"""Who an overdue supplier task escalates to: the person titled Purchase Manager, else the Manager role, never the
task's own owner, else nobody."""

from datetime import UTC, date, datetime

from confirmation_support import send_p
from sqlalchemy import text
from sqlalchemy.orm import Session
from test_orders import PASSWORD, shop  # noqa: F401 - fixtures
from test_sourcing import Outbox, db, outbox  # noqa: F401 - fixtures

from p2p.agents import autonomy, supplier_comms
from p2p.formulas.calendar import pin_today
from p2p.platform import sod, users

SENT = date(2026, 11, 26)


def _sent(shop: Session, outbox: Outbox, *, title: bool) -> dict[str, int]:  # noqa: F811
    """A sent order nobody answers; the title Purchase Manager is on U5 (the procurement login) or on nobody."""
    po_no, logins, _ = send_p(shop, outbox, on=SENT)
    shop.execute(text("update org_user set designation = null where designation = 'Purchase Manager'"))
    if title:
        shop.execute(text("update org_user set designation = 'Purchase Manager' where code = 'U5'"))
    shop.commit()
    autonomy.configure(shop, sod.user(1), supplier_comms.DECISION_REMIND, level="auto")
    return logins


def _hand_over(shop: Session) -> tuple[list[int], int]:
    for day in [date(2026, 11, n) for n in range(27, 31)] + [date(2026, 12, n) for n in range(1, 13)]:
        pin_today(day)
        supplier_comms.chase_run(
            shop, shop.info["slug"], as_of=day, now=datetime(day.year, day.month, day.day, 4, 15, tzinfo=UTC)
        )
    shop.rollback()
    chain, owner = shop.execute(text("select escalation_chain, assignee from task where kind = 'po_ack_overdue'")).one()
    return [int(x) for x in chain], int(owner)


def _manager(shop: Session, name: str) -> int:
    return users.create_user(shop.info["slug"], f"mgr{shop.info['sfx']}@x.example", PASSWORD, name, "Manager")


def test_a_company_with_a_purchase_manager_escalates_to_them_before_the_manager_role(
    shop: Session,
    outbox: Outbox,  # noqa: F811
) -> None:
    logins = _sent(shop, outbox, title=True)
    _manager(shop, "Manager Mira")
    chain, owner = _hand_over(shop)
    assert chain == [logins["procurement"]] and owner == logins["buyer"]


def test_a_company_with_only_a_manager_role_user_escalates_to_that_user(
    shop: Session,
    outbox: Outbox,  # noqa: F811
) -> None:
    logins = _sent(shop, outbox, title=False)
    manager = _manager(shop, "Manager Mira")
    chain, owner = _hand_over(shop)
    assert chain == [manager] and owner == logins["buyer"]


def test_a_company_with_neither_has_an_empty_chain(
    shop: Session,
    outbox: Outbox,  # noqa: F811
) -> None:
    _sent(shop, outbox, title=False)
    chain, _ = _hand_over(shop)
    assert chain == []


def test_the_task_owner_is_never_their_own_escalation(
    shop: Session,
    outbox: Outbox,  # noqa: F811
) -> None:
    logins = _sent(shop, outbox, title=False)
    shop.execute(text("insert into user_role (user_id, role) values (:u, 'Manager')"), {"u": logins["buyer"]})
    other = _manager(shop, "Manager Mira")
    shop.commit()
    chain, owner = _hand_over(shop)
    assert owner == logins["buyer"] and chain == [other]
