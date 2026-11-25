"""The setup checklist (WP2): what this company still has to do before go-live, in the order it does it.

Every item is one of readiness's own checks (`platform/readiness.py`), with readiness's own answer - the same codes, the
same problems, the same severity. This module adds nothing of its own but the order, the profile's say about the area
(mandatory, optional or hidden) and the words for what to do. There is therefore no second opinion about whether the
company is set up: fix the checklist's cause and the go-live readiness check changes with it.

Read only. Reading audits nothing.
"""

from datetime import date
from typing import Any

from sqlalchemy.orm import Session

from p2p.platform import profiles, readiness


def view(db: Session, slug: str, *, group: str = "all", on: date | None = None) -> dict[str, Any]:
    """The checklist: the areas of the company's profile, each with the readiness checks that prove it."""
    result = readiness.check(db, slug, group=group, on=on)
    by_area: dict[str, list[readiness.Check]] = {}
    for found in result.checks:
        by_area.setdefault(found.code, []).append(found)
    areas = []
    for area in profiles.AREAS:
        checks = by_area.get(area.code)
        if not checks:  # hidden for this profile, or not in the group asked
            continue
        blocked = any(not c.ok and c.severity == "blocker" for c in checks)
        areas.append(
            {
                "code": area.code,
                "title": area.title,
                "help": area.help,
                "applicability": checks[0].applicability,
                "ok": all(c.ok for c in checks),
                "blocked": blocked,
                "checks": [c.view() for c in checks],
            }
        )
    done = sum(1 for a in areas if a["ok"])
    who = profiles.of(result.profile)
    return {
        "profile": {"code": who.code, "name": who.name, "description": who.description},
        "profiles": [{"code": p.code, "name": p.name, "description": p.description} for p in profiles.PROFILES],
        "state": result.state,
        "ready": result.ready,
        "checked_at": result.checked_at.isoformat(),
        "areas": areas,
        "counts": {
            "areas": len(areas),
            "done": done,
            "open": len(areas) - done,
            "blockers": sum(1 for a in areas if a["blocked"]),
            "warnings": sum(1 for a in areas if not a["ok"] and not a["blocked"]),
        },
    }
