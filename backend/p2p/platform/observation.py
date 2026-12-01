"""Scope of the read-only manager views."""

from sqlalchemy import text
from sqlalchemy.orm import Session

from p2p.approvals import rules
from p2p.masters import org
from p2p.platform import auth, notifications, permissions


def manager_locations(db: Session, user_id: int, action: str) -> list[str] | None:
    person = org.person_by_email(db, notifications.email_of(user_id))
    tier = auth._dashboard_key(  # noqa: SLF001 - use the same tier mapping as /auth/me
        "Approver", person.designation if person else None, rules.roles_for_person(db, person.code) if person else []
    )
    allowed = {"plant_head"} if action == "plant_operations.view" else {"plant_head", "purchase_manager", "director"}
    if tier not in allowed:
        raise permissions.refused(action)
    locations = set(
        db.execute(
            text("""
            select r.scope_location from user_role r join role_permission p on p.role = r.role
            where r.user_id = :u and p.action = :a and r.scope_department is null
        """),
            {"u": user_id, "a": action},
        ).scalars()
    )
    if not locations:
        raise permissions.refused(action)
    if tier == "plant_head":
        own = auth._work_locations(db, {None}, tier, person)  # noqa: SLF001 - same plant mapping as /auth/me
        return [code for code in own if None in locations or code in locations]
    return None if None in locations else sorted(code for code in locations if code is not None)
