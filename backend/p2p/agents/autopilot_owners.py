"""Resolve the named people who can take over stopped Autopilot transitions."""

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date
from decimal import Decimal, DecimalException
from typing import Any

from sqlalchemy import text
from sqlalchemy.orm import Session

from p2p.agents import capabilities
from p2p.agents.autopilot_policy import money
from p2p.approvals import deputies, rules, workflow
from p2p.formulas.money import to_decimal
from p2p.formulas.orders import approval_value
from p2p.platform import notifications, permissions

BUYER_STOPS = {
    "supplier_ineligible",
    "contract_no_room",
    "price_jump",
    "too_few_quotes",
    "too_few_suppliers",
    "daily_cap",
}
ROLE_GRANTS = {"buyer": "Buyer", "planner": "Planner", "budget_owner": "Finance", "rules_admin": "Admin"}


@dataclass(frozen=True)
class Owner:
    user_id: int | None
    role: str
    missing: str | None = None
    delegate_for: str | None = None
    rule: rules.Source | None = None


def _scope(facts: Mapping[str, Any], location: str | None) -> dict[str, Any]:
    return {"location": location, "department": facts.get("department")}


def _stop_role(code: str, facts: Mapping[str, Any]) -> str | None:
    if code in BUYER_STOPS or (code == "duplicate" and facts.get("source_kind") == "erp_pr"):
        return "buyer"
    return {
        "stale_data": "planner",
        "duplicate": "manager",
        "no_budget": "budget_owner",
        "unclear_rule": "rules_admin",
        "over_limit_request": "request approval rule",
        "over_limit_po": "PO approval rule",
    }.get(code)


def _budget_people(db: Session, facts: Mapping[str, Any]) -> list[str]:
    groups = facts.get("budget", [])
    for group in groups if isinstance(groups, list) else [groups]:
        if not isinstance(group, Mapping):
            continue
        if (
            group.get("locked")
            or group.get("available") is None
            or money(group["taxable"]) > to_decimal(group["available"])
        ):
            level = group.get("level")
            if level == "department":
                return [
                    rules.resolve_role(
                        db, "dept_head", department=group.get("department"), default_source="department_head"
                    )
                ]
            if level in {"location", "cost_centres"}:
                return [
                    rules.resolve_role(
                        db, "location_head", location=group.get("location"), default_source="location_head"
                    )
                ]
            centres = group.get("cost_centres") or []
            return (
                list(
                    db.execute(
                        text(
                            "select distinct owner_user from cost_centre where code = any(:codes) "
                            "and active and owner_user is not null order by owner_user"
                        ),
                        {"codes": centres},
                    ).scalars()
                )
                if centres
                else []
            )
    return []


def resolve(
    db: Session,
    tenant: str,
    action: str,
    code: str,
    subject: Mapping[str, Any],
    facts: Mapping[str, Any],
    permission: str,
    on: date,
) -> Owner:
    role = _stop_role(code, facts)
    active = set(capabilities.active_people(tenant))
    excluded = {str(person).removeprefix("user:") for person in facts.get("excluded_user_ids", [])}
    where = _scope(facts, subject.get("location"))
    requester = facts.get("requester")

    def available(user_id: int | None) -> bool:
        return user_id in active and str(user_id) not in excluded

    def eligible(person: str) -> bool:
        login = notifications.login_of(db, tenant, person)
        return (
            person != requester
            and login is not None
            and available(login)
            and permissions.can(
                db,
                login,
                permission,
                **where,
            )
        )

    def named(person: str, name: str, source: rules.Source | None = None) -> Owner | None:
        if not eligible(person):
            return None
        delegate = rules.deputy_on(db, person, on, cover=deputies.APPROVALS)
        deputy = notifications.login_of(db, tenant, delegate)
        if (
            delegate
            and delegate != requester
            and available(deputy)
            and deputy is not None
            and permissions.can_anywhere(
                db,
                deputy,
                permission,
            )
        ):
            return Owner(deputy, name, delegate_for=person, rule=source)
        return Owner(notifications.login_of(db, tenant, person), name, rule=source)

    try:
        if code in {"over_limit_request", "over_limit_po"}:
            document = "request" if code == "over_limit_request" else "po"
            value = money(facts.get("approval_value", facts.get(f"{document}_taxable")))
            category, spend = facts.get("category"), facts.get("spend_type", "ANY")
            if document == "po":
                from p2p.orders import workflow as orders

                po = db.execute(text("select * from po where no = :no"), {"no": subject["ref"]}).mappings().first()
                if po is not None:
                    excluded.update(
                        str(notifications.login_of(db, tenant, person)) for person in orders.makers(db, dict(po))
                    )
                    value = approval_value(dict(po))
                    where["location"] = po["ship_to_location"]
                    if spend == "ANY":
                        spend = "capex" if po["po_type"] == "capex" else "opex"
            while True:
                rule = rules.human_rule(db, document, value, on, category=category, spend_type=spend, **where)
                try:
                    steps = rules.resolve_chain(
                        db,
                        rule.roles,
                        requester=requester,
                        on_date=on,
                        sources=rule.sources,
                        eligible=eligible,
                        **where,
                    )
                    step = steps[0]
                    if owner := named(step.approver, step.role, step.source):
                        return owner
                except rules.ApprovalRuleError:
                    if document != "po":
                        raise
                # The PO approval workflow climbs a band when the current tier cannot act.
                if document != "po":
                    break
                value = rule.max_value + Decimal("0.01")
        elif role == "manager":
            person = rules.resolve_role(db, role, requester=requester, default_source="requester_manager", **where)
            if owner := named(person, role):
                return owner
        elif role:
            people = _budget_people(db, facts) if role == "budget_owner" else []
            if not people:
                if rules.role_configured(db, role):
                    people = [rules.resolve_role(db, role, requester=requester, eligible=eligible, **where)]
                else:
                    candidates = db.execute(
                        text("""
                            select ur.user_id from user_role ur join role_permission rp on rp.role = ur.role
                            left join user_profile up on up.user_id = ur.user_id
                            where ur.role = :role and rp.action = :permission
                            and (ur.scope_location is null or ur.scope_location = :location)
                            and (ur.scope_department is null or ur.scope_department = :department)
                            order by (ur.scope_location is not null)::int + (ur.scope_department is not null)::int desc,
                                     up.display_name, ur.user_id
                        """),
                        {**where, "role": ROLE_GRANTS[role], "permission": permission},
                    ).scalars()
                    for login in candidates:
                        if available(login):
                            holder = workflow.org_code_of(db, login)
                            if holder:
                                if owner := named(holder, role):
                                    return owner
                            else:
                                return Owner(login, role)
            for person in people:
                if owner := named(person, role):
                    return owner
        else:
            # Switch-off and other action-level handovers keep their existing scoped dispatch.
            nominated = (facts.get("owners") or {}).get(code, (facts.get("owners") or {}).get(action))
            for login in sorted(active):
                if (
                    (nominated is None or str(login) == str(nominated))
                    and available(login)
                    and permissions.can(
                        db,
                        login,
                        permission,
                        **where,
                    )
                ):
                    return Owner(login, action)
    except (rules.ApprovalRuleError, DecimalException, ValueError, TypeError, KeyError):
        pass

    missing = role or action
    try:
        director = rules.resolve_role(db, "director", **where)
    except rules.ApprovalRuleError:
        return Owner(None, missing, missing)
    for candidate in (rules.deputy_on(db, director, on, cover=deputies.APPROVALS), director):
        director_login = notifications.login_of(db, tenant, candidate)
        if candidate != requester and available(director_login):
            return Owner(director_login, "director", missing)
    return Owner(None, missing, missing)


def can_act(
    db: Session,
    tenant: str,
    user_id: int,
    permission: str,
    evidence: Mapping[str, Any],
    location: str | None,
    on: date,
) -> bool:
    """Recheck the recorded deputy's assignment and the delegator's scope when retrying."""
    where = _scope(evidence, location)
    if not (principal := evidence.get("delegate_for")):
        return permissions.can(db, user_id, permission, **where)
    original = notifications.login_of(db, tenant, principal)
    deputy = rules.deputy_on(db, principal, on, cover=deputies.APPROVALS)
    return (
        original is not None
        and original in capabilities.active_people(tenant)
        and notifications.login_of(db, tenant, deputy) == user_id
        and permissions.can_anywhere(db, user_id, permission)
        and permissions.can(db, original, permission, **where)
    )
