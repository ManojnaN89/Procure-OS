"""Shared setup for the ERP -> MRP -> RFQ evals (E201-E207).

A company is built the way the new-flow tests build it: `demo.reset_company(..., state="setup")`, and with the simulated
ERP's sync at reset (`with_mrp=True`) when the eval wants the brief's stock, its held lots and its safety stock. The
actions run the flow's own services, as the person who holds each job. No expected figure lives here: every eval states
its own oracle from the dataset's files.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from typing import Any

import lib
from sqlalchemy import text
from sqlalchemy.orm import Session

PLANT = "PLT-CKN"  # the pump plant the demo company's plan is at (erp/production_plan.csv)
ERP = lib.DATASET / "erp"
# a planned quantity of these units is a whole number of pieces: it is rounded up (the unit's own rule, 8 Dec)
WHOLE_UNITS = frozenset({"NOS", "EA", "EACH", "SET", "PCS", "PC", "PRS", "PAIR", "UNT", "UNIT"})
ERP_FILES = ("items", "bom", "stock_on_hand", "open_pos", "production_plan", "mrp_expected")


# ---- what the dataset's ERP folder holds (the oracle's raw side) --------------------------------------


def erp_rows(name: str) -> list[dict[str, str]]:
    """One of the six files in the dataset's `erp/` folder, read as the plain CSV it is."""
    return lib.rows("erp", name)


def missing_erp() -> str | None:
    """Why the ERP files cannot be read, or None when all six are there."""
    missing = [name for name in ERP_FILES if not (ERP / f"{name}.csv").is_file()]
    if not missing:
        return None
    return (
        f"the dataset has no erp/{', '.join(missing)}.csv: make it with "
        "`python -I datagen/generator/company_profile.py apex`"
    )


# ---- what the answer key says about an item, and how a release may split it ------------------------------------


def key_quantity_ok(planned: Any, uom: str, parts: list[Any]) -> bool:
    """Do the quantities of an item's lines add up to the answer key's planned quantity? The release writes one line per
    production order (each in its own need-by day), and a quantity of whole pieces (NOS and the like) is rounded up on
    each line: so the lines add up to the key's quantity rounded up, and at most one piece more for each extra line."""
    from decimal import ROUND_CEILING, Decimal

    total, want = sum((Decimal(str(q)) for q in parts), Decimal(0)), Decimal(str(planned))
    if uom.upper() not in WHOLE_UNITS:
        return total == want
    low = want.to_integral_value(rounding=ROUND_CEILING)
    return low <= total <= low + max(len(parts) - 1, 0)


# ---- results -----------------------------------------------------------------------------------------


def skip(out: lib.Outcome, why: str) -> lib.Outcome:
    out.notes.append(why)
    out.metrics["skipped"] = why
    out.skipped = True  # type: ignore[attr-defined]
    return out


def check(out: lib.Outcome, ok: bool, message: str, severity: str = "high") -> bool:
    if not ok:
        out.find(severity, message)
    return bool(ok)


# ---- a company, its people, and the flow's steps ------------------------------------------------------


@dataclass
class Company:
    slug: str
    db: Session

    def uid(self, email: str) -> int:
        from p2p.platform import users

        found = users.user_id_by_email(self.slug, email)
        if found is None:
            raise AssertionError(f"the demo company has no login {email}")
        return found

    def email(self, person_code: str) -> str:
        found = self.db.execute(text("select email from org_user where code = :c"), {"c": person_code}).scalar()
        if not found:
            raise AssertionError(f"{person_code} has no email in the organisation")
        return str(found)

    def login(self, role: str) -> int:
        """The login of the person holding an organisation role, at the plant first (as the tracker picks them).
        Apex has four roles: the store, the planner and the requester jobs are Operations' (as the demo's own reset
        picks them)."""
        for held in (role, "operations") if role in ("store", "planner", "requester") else (role,):
            email = self.db.execute(
                text(
                    "select o.email from org_user o join org_user_role r on r.user_code = o.code "
                    "where lower(r.role) = lower(:role) and o.email is not null "
                    "order by (o.location_code is not distinct from :loc) desc, o.code limit 1"
                ),
                {"role": held, "loc": PLANT},
            ).scalar()
            if email:
                return self.uid(str(email))
        raise AssertionError(f"nobody in the demo company holds the {role} role")

    def close(self) -> None:
        from p2p.platform import routing, tenants

        self.db.close()
        routing.clear_engine_cache()
        tenants.drop_tenant(self.slug)


def make(prefix: str, *, with_mrp: bool = True, autopilot: bool = False) -> Company:
    """The Apex demo company in setup: `with_mrp=True` also sets the brief's stock and syncs the simulated ERP. These
    evals follow the person-confirmed flow, so the company's Autopilot policy is published off from the start (as
    `block1.Company.reset` does); `autopilot=True` leaves it on."""
    import dataclasses

    from p2p.platform import demo, routing, tenants

    slug = f"{prefix}{uuid.uuid4().hex[:6]}"
    company = demo.company("apex")
    policy = company.data.get("autopilot_policy")
    if not autopilot and policy:
        company = dataclasses.replace(company, data={**company.data, "autopilot_policy": {**policy, "enabled": False}})
    demo.reset_company(company, lib.DATASET, credentials=None, slug=slug, state="setup", with_mrp=with_mrp)
    return Company(slug, Session(routing.engine_for(slug)))


def run_mrp(company: Company) -> dict[str, Any]:
    from p2p.mrp import service
    from p2p.platform.sod import user

    return service.run(company.db, user(company.login("planner")), today=lib.TODAY)


def release(company: Company, run_no: str) -> dict[str, Any]:
    from p2p.mrp import service
    from p2p.platform.sod import user

    return service.release(company.db, run_no, user(company.login("planner")))


def proposed_check(company: Company) -> dict[str, Any]:
    """The one store check a released MRP run leaves for the storekeeper."""
    row = (
        company.db.execute(
            text("select id, no, mr_no, status from stock_check where status = 'proposed' order by id desc limit 1")
        )
        .mappings()
        .one()
    )
    return dict(row)


def confirm(company: Company, check_id: int) -> dict[str, Any]:
    from p2p.platform.sod import user
    from p2p.requests import stock_check

    return stock_check.confirm(company.db, user(company.login("store")), int(check_id), tenant=company.slug)


def submit_and_approve(company: Company, request_no: str) -> str:
    """The request's owner submits it, then every pending step is decided by the person it names."""
    from p2p.approvals import workflow
    from p2p.platform.sod import user

    owner = company.db.execute(text("select owner_code from request where no = :n"), {"n": request_no}).scalar()
    if not owner:
        raise AssertionError(f"{request_no} has no owner to submit it")
    status = workflow.submit(
        company.db, company.slug, request_no, user(company.uid(company.email(str(owner)))), today=lib.TODAY
    ).status
    for _ in range(10):
        if status not in ("submitted", "pending"):
            break
        step = (
            company.db.execute(
                text(
                    "select approver, delegate from approval_step where request_no = :n and status = 'pending' "
                    "order by round, step limit 1"
                ),
                {"n": request_no},
            )
            .mappings()
            .first()
        )
        if step is None:  # a rule already approved it on submission
            break
        person = str(step["delegate"] or step["approver"])
        status = workflow.approve(company.db, company.slug, request_no, company.uid(company.email(person)))
    return str(company.db.execute(text("select status from request where no = :n"), {"n": request_no}).scalar_one())


def source(company: Company, request_no: str) -> Any:
    from p2p.platform.sod import user
    from p2p.sourcing import service

    return service.source_request(company.db, company.slug, request_no, user(company.login("buyer")), as_of=lib.TODAY)
