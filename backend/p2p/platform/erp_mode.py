"""How the company runs, ERP or standalone: one setting (the operating profile) and what follows from it.

With an ERP, the ERP owns the items and the bills of materials: a person does not edit them here, and they are kept up to
date by its import. Standalone, no item field is the ERP's, so the Planner adds and changes items and bills, and the
company's own MRP runs. The profile also sets the MRP stage mode (the ERP sends its own MRP results, or MRP runs here).

`apply` is the one place that carries the choice into the field ownership matrix (`field_owner`, `erp/ownership.py`) and
the autopilot policy; it is called when the profile changes and when a demo company is configured.
"""

from datetime import datetime
from typing import Any

from sqlalchemy import text
from sqlalchemy.orm import Session

from p2p.erp import ownership
from p2p.formulas.calendar import business_today
from p2p.platform import audit, profiles
from p2p.platform.sod import Actor


class ErpModeError(Exception):
    """A change the company's mode does not allow, in words for the person who tried it."""


def profile_of(db: Session) -> str:
    return str(db.execute(text("select operating_profile from company limit 1")).scalar() or profiles.DEFAULT)


def has_erp(db: Session) -> bool:
    return profiles.has_erp(profile_of(db))


def manufactures(db: Session) -> bool:
    return profiles.manufactures(profile_of(db))


def facts(db: Session) -> dict[str, Any]:
    """What the screens need to know about the way the company runs (`/api/me`)."""
    from p2p.agents import autopilot_policy  # noqa: PLC0415 - the stage mode the server enforces, not the profile's wish

    profile = profile_of(db)
    return {
        "has_erp": profiles.has_erp(profile),
        "manufactures": profiles.manufactures(profile),
        "mrp_from_erp": autopilot_policy.stage_mode(db, "mrp", business_today()) == "erp",
    }


def require_planner_owned(db: Session, entity: str, fields: list[str] | tuple[str, ...]) -> None:
    """Refuse a person's change to a field the ERP keeps, naming it (the items of a company that has an ERP)."""
    try:
        ownership.refuse_edit(db, entity, dict.fromkeys(fields))
    except ownership.OwnershipError as exc:
        raise ErpModeError(str(exc)) from None


def _wanted(has_an_erp: bool) -> dict[tuple[str, str], str]:
    """The owner of every field this mode names: the item's thirteen, and what a sync carries of the other masters."""
    from p2p.erp.entity_import import MASTERS  # noqa: PLC0415 - heavy; only when the mode is applied

    owner = "erp" if has_an_erp else "platform"
    wanted = {("item", field): owner for field in ownership.ERP_DEFAULT["item"]}
    if not has_an_erp:  # a sync must never overwrite what a person here edits
        for spec in MASTERS.values():
            if spec.name != "item":
                wanted.update({(spec.name, field): "platform" for field in ownership.carried(spec.name)})
    return wanted


def _ownership_changes(db: Session, profile: str) -> list[tuple[str, str, str]]:
    current = {(r.entity, r.field): r.owner for r in ownership.matrix(db)}
    return [(e, f, o) for (e, f), o in _wanted(profiles.has_erp(profile)).items() if current.get((e, f)) != o]


def items_kept_by(db: Session) -> str:
    """Who the matrix says keeps the item's fields: `erp`, `platform`, or `mixed` (set one by one on the ERP screen)."""
    owners = {r.owner for r in ownership.matrix(db, "item") if r.field in ownership.ERP_DEFAULT["item"]}
    return owners.pop() if len(owners) == 1 else "mixed"


def ownership_follows(db: Session, profile: str) -> bool:
    """Whether the ownership matrix already says what the profile says."""
    stale = db.execute(
        text("select count(*) from field_owner where entity <> 'item' and owner = 'platform' and set_by is null")
    ).scalar_one()
    return not _ownership_changes(db, profile) and not (profiles.has_erp(profile) and stale)


def follow_ownership(db: Session, actor: Actor, profile: str, *, reason: str) -> int:
    """Set the ownership matrix to what the profile says, in one audited step. Returns the number of rows changed."""
    has_an_erp = profiles.has_erp(profile)
    changes = _ownership_changes(db, profile)
    for entity, field, owner in changes:
        db.execute(
            text(
                "insert into field_owner (entity, field, owner, set_by, set_at) values (:e, :f, :o, null, now()) "
                "on conflict (entity, field) do update set owner = :o, set_by = null, set_at = now()"
            ),
            {"e": entity, "f": field, "o": owner},
        )
    changed = len(changes)
    if has_an_erp:  # the platform rows seeded for the standalone mode go back to the connector's own list
        removed = db.execute(
            text("delete from field_owner where entity <> 'item' and owner = 'platform' and set_by is null returning 1")
        )
        changed += len(removed.all())
    if changed:
        audit.record(
            db,
            actor,
            "company.field_owner_follows_profile",
            "field_owner",
            profile,
            after={"profile": profile, "rows_changed": changed, "items_owned_by": "erp" if has_an_erp else "platform"},
            reason=reason,
        )
    return changed


def follow_stage_modes(db: Session, tenant: str, actor: Actor, profile: str, *, reason: str, now: datetime) -> bool:
    """Publish a new autopilot policy when the MRP stage mode differs from the profile's (a stage a person switched off
    stays off). Returns whether one was published."""
    from p2p.agents import autopilot_policy  # noqa: PLC0415 - the policy module is another area's; read and publish only

    want = profiles.mrp_mode(profile)
    current = autopilot_policy.policy_in_force(db, now.date())
    if current.mrp_mode in (want, "off"):
        return False
    latest = int(db.execute(text("select max(revision) from autopilot_policy_version")).scalar_one())
    values = {**current.model_dump(include=set(autopilot_policy.PolicyValues.model_fields)), "mrp_mode": want}
    autopilot_policy.publish(
        db,
        tenant,
        actor,
        autopilot_policy.PolicyEdit(
            **values,
            expected_revision=latest,
            effective_from=now.date(),
            reason=f"The company profile changed: {reason}",
        ),
        now=now,
    )
    return True
