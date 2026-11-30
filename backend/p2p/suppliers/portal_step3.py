"""D60 settings notification, stub until step 3 merges."""

import json
from typing import Any

from sqlalchemy import text
from sqlalchemy.orm import Session

from p2p.platform import audit, emails, notifications, setting_changes
from p2p.platform.sod import Actor


def record_applied(
    db: Session, actor: Actor, *, tenant: str, area: str, key: str, old: Any, new: Any, reason: str
) -> int:
    shared = getattr(setting_changes, "record_applied", None)
    if shared is not None:
        return int(shared(db, actor, tenant=tenant, area=area, key=key, old=old, new=new, reason=reason))
    before, after = json.dumps(old, default=str), json.dumps(new, default=str)
    change_id = int(
        db.execute(
            text(
                "insert into setup_change (by_user, area, key, old_value, new_value, reason) "
                "values (:u, :a, :k, cast(:o as jsonb), cast(:n as jsonb), :r) returning id"
            ),
            {"u": actor.id, "a": area, "k": key, "o": before, "n": after, "r": reason},
        ).scalar_one()
    )
    audit.record(db, actor, "setup.change", area, key, before=old, after=new, reason=reason)
    director = db.execute(
        text(
            "select u.code from org_user u join approver_role r on r.value = u.designation "
            "where u.active and r.role = 'director' and r.source = 'designation' order by u.code limit 1"
        )
    ).scalar()
    recipient = notifications.login_of(db, tenant, director)
    address = notifications.email_of(recipient) if recipient is not None else None
    if address:
        emails.send_linked_email(
            db,
            address,
            "Supplier portal policy changed",
            f"Changed by {actor.id}.\nPrevious setting: {before}\nNew setting: {after}\nReason: {reason}",
            linked_type="setup_change",
            linked_ref=str(change_id),
        )
    else:
        audit.record(
            db,
            actor,
            "setup.director_notification_pending",
            "setup_change",
            change_id,
            reason="No active director is configured",
        )
    return change_id
