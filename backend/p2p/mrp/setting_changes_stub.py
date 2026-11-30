"""Audit bridge, stub until step 3 merges."""

import json
from typing import Any

from sqlalchemy import text
from sqlalchemy.orm import Session

from p2p.platform import audit
from p2p.platform.sod import Actor


def record_applied(
    db: Session,
    actor: Actor,
    *,
    tenant: str,
    area: str,
    key: str,
    old: Any,
    new: Any,
    reason: str,
) -> int:
    change_id = db.execute(
        text("""
        insert into setup_change (by_user, area, key, old_value, new_value, reason)
        values (:actor, :area, :key, cast(:old as jsonb), cast(:new as jsonb), :reason) returning id
        """),
        {
            "actor": actor.identity,
            "area": area,
            "key": key,
            "old": json.dumps(old, default=str),
            "new": json.dumps(new, default=str),
            "reason": reason,
        },
    ).scalar_one()
    audit.record(db, actor, "setup.change", area, key, before=old, after=new, reason=reason)
    return int(change_id)
