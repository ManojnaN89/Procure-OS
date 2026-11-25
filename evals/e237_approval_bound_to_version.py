"""E237: an approval is given to the request the approver was shown, and not to one that changed under them.

Independence: the eval's own rule from the plan (G8) — a decision may only be taken on the facts the step was opened
with. It builds the request, moves a need-by the way the ERP's demand change does, and reads only the platform's rows
(`request`, `approval_step`, `request_version`, the audit log) with plain SQL. It recomputes from each version's own
snapshot JSON whether the quantities, dates and values are what it expects; it never asks the platform whether an
approval was stale.

A request that changed after submission must come back to its requester, and the second submission is a new version
that can then be approved.
"""

from __future__ import annotations

import csv
import json
from decimal import Decimal

import lib
import org_flow
from lib import World
from sqlalchemy import text

ID = "E237"
TITLE = "An approval is bound to the version the approver was given: a moved need-by sends the request back"
REQUIREMENT = (
    "Plan §1.9 row 2 / G8: no request version existed, and an ERP demand change could move a need-by on a submitted "
    "request without the approval noticing"
)
PREFIX = "e237"


def _csv(name: str) -> list[dict[str, str]]:
    with (lib.DATASET / "master" / f"{name}.csv").open(
        encoding="utf-8", newline=""
    ) as fh:
        return list(csv.DictReader(fh))


def _approver_with_a_login(world: World) -> tuple[str, str, str]:
    """A requester whose manager has a login, that manager, and the department they share: the chain the dataset's own
    rule table turns a manager approval into."""
    managers = set(world.org_logins)
    for person in _csv("user"):
        if (
            person["manager_code"] in managers
            and person["code"] != person["manager_code"]
        ):
            return person["code"], person["manager_code"], person["department_code"]
    raise AssertionError("no person of the dataset has a manager with a login")


def run(ctx: object) -> lib.Outcome:
    out = lib.Outcome(True)
    why = org_flow.missing_masters()
    if why:
        return org_flow.skip(out, why)
    from p2p.approvals import workflow
    from p2p.platform import sod

    world: World = lib.build_world(PREFIX, with_stock=False)
    try:
        db = world.db
        requester, manager, department = _approver_with_a_login(world)
        location = next(
            r for r in _csv("location") if r["is_stock_location"].lower() == "true"
        )["code"]
        item = _csv("item")[0]["code"]
        # 50,000 is above every automatic band the demo companies set, so a person has to decide it
        value, qty, price = Decimal("50000.00"), Decimal(500), Decimal(100)
        for no, need_by in (("E237-1", "2026-12-01"), ("E237-2", "2026-12-01")):
            db.execute(
                text(
                    "insert into request (no, requester, department_code, ship_to_location, type, channel, status, "
                    "total_value, need_by) values (:n, :r, :d, :l, 'goods', 'form', 'draft', :t, :nb)"
                ),
                {
                    "n": no,
                    "r": requester,
                    "d": department,
                    "l": location,
                    "t": value,
                    "nb": need_by,
                },
            )
            db.execute(
                text(
                    "insert into request_line (request_no, line_no, item_code, qty, uom, est_price, need_by) "
                    "values (:n, 1, :i, :q, 'NOS', :p, :nb)"
                ),
                {"n": no, "i": item, "q": qty, "p": price, "nb": need_by},
            )
        db.commit()

        # ---- the version the approver is given ----------------------------------------------------------------
        submitted = workflow.submit(
            db,
            world.slug,
            "E237-1",
            sod.user(world.logins["Requester"]),
            today=lib.TODAY,
        )
        org_flow.check(
            out,
            bool(submitted.approvers),
            "the request approved itself; the eval needs a person's decision",
        )
        step = db.execute(
            text(
                "select approver, request_version from approval_step where request_no = 'E237-1' and status = 'pending'"
            )
        ).first()
        org_flow.check(out, step is not None, "no step is waiting for a decision")
        if step is None:
            return out
        approver, bound = str(step[0]), int(step[1])
        org_flow.check(
            out,
            approver == manager,
            f"the step is for {approver}, the dataset's own manager is {manager}",
        )
        kept = db.execute(
            text(
                "select snapshot from request_version where request_no = 'E237-1' and version = :v"
            ),
            {"v": bound},
        ).scalar_one()
        snapshot = json.loads(kept) if isinstance(kept, str) else kept
        org_flow.check(
            out,
            snapshot["lines"][0]["need_by"] == "2026-12-01",
            f"the version the approver was given says the need-by is {snapshot['lines'][0]['need_by']}, not 1 Dec 2026",
        )
        org_flow.check(
            out,
            len(snapshot["lines"][0]["allocations"]) == 0,
            "the version invented allocations the line does not have",
        )

        # ---- the ERP moves the need-by after submission (what requests/demand_changes does) --------------------
        db.execute(
            text(
                "update request_line set need_by = '2026-12-20' where request_no = 'E237-1' and line_no = 1"
            )
        )
        db.commit()
        refused = None
        try:
            workflow.approve(
                db, world.slug, "E237-1", world.org_logins[approver], "fine"
            )
        except Exception as exc:  # noqa: BLE001 - a refusal is the answer we want
            refused = str(exc)
        org_flow.check(
            out,
            refused is not None,
            "an approval was given to a request that changed after it was given",
        )
        row = db.execute(
            text("select status, decision_reason from request where no = 'E237-1'")
        ).one()
        org_flow.check(
            out,
            row[0] == "returned",
            f"the request is {row[0]} after a stale approval was refused",
        )
        org_flow.check(
            out,
            "20 Dec 2026" in (row[1] or "") and "01 Dec 2026" in (row[1] or ""),
            f"the request does not say which date moved: {row[1]}",
        )
        org_flow.check(
            out,
            db.execute(
                text(
                    "select status from request_version where request_no = 'E237-1' and version = :v"
                ),
                {"v": bound},
            ).scalar_one()
            == "superseded",
            "the version the approver was given is still the one in play",
        )
        org_flow.check(
            out,
            db.execute(
                text(
                    "select count(*) from audit_event where action = 'request.approval_stale' and entity_id = 'E237-1'"
                )
            ).scalar_one()
            == 1,
            "the stale approval is not in the audit log",
        )
        org_flow.check(
            out,
            db.execute(
                text(
                    "select count(*) from approval_step where request_no = 'E237-1' and status = 'pending'"
                )
            ).scalar_one()
            == 0,
            "a step is still waiting for a decision after the request came back",
        )

        # ---- submitted again: a new version, which can be approved -------------------------------------------
        workflow.submit(
            db,
            world.slug,
            "E237-1",
            sod.user(world.logins["Requester"]),
            today=lib.TODAY,
        )
        org_flow.check(
            out,
            workflow.approve(
                db, world.slug, "E237-1", world.org_logins[approver], "as it now stands"
            )
            == "approved",
            "the request could not be approved after it was submitted again",
        )
        versions = {
            int(r[0]): (r[1], json.loads(r[2]) if isinstance(r[2], str) else r[2])
            for r in db.execute(
                text(
                    "select version, status, snapshot from request_version where request_no = 'E237-1'"
                )
            )
        }
        org_flow.check(
            out,
            sorted(versions) == [1, 2],
            f"the request has versions {sorted(versions)}, not 1 and 2",
        )
        if sorted(versions) == [1, 2]:
            org_flow.check(
                out, versions[2][0] == "approved", f"version 2 is {versions[2][0]}"
            )
            org_flow.check(
                out,
                versions[2][1]["lines"][0]["need_by"] == "2026-12-20",
                "the approved version does not carry the date that was moved",
            )
        org_flow.check(
            out,
            db.execute(
                text("select status from request where no = 'E237-1'")
            ).scalar_one()
            == "approved",
            "the request is not approved after the second submission",
        )

        # ---- a control: a request nothing happened to is approved on its first version ------------------------
        workflow.submit(
            db,
            world.slug,
            "E237-2",
            sod.user(world.logins["Requester"]),
            today=lib.TODAY,
        )
        org_flow.check(
            out,
            workflow.approve(
                db, world.slug, "E237-2", world.org_logins[approver], "fine"
            )
            == "approved",
            "a request that did not change could not be approved",
        )
        org_flow.check(
            out,
            db.execute(
                text("select count(*) from request_version where request_no = 'E237-2'")
            ).scalar_one()
            == 1,
            "a request that did not change has more than one version",
        )

        out.metrics["requester"] = requester
        out.metrics["approver"] = approver
        out.notes.append(
            "The rule checked is the plan's: a decision is only good for the facts the step was opened with. The "
            "platform's own words for the change are compared with the dates the eval moved."
        )
        return out
    finally:
        org_flow.close(world)
