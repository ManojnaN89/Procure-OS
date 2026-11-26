"""E214: the operating profile decides what a company must set up (WP2), written from the review's WP2 and §2.2 row 7.

A company chooses one of three profiles - manufacturing planned in an ERP, manufacturing planned here, services and
trading - and the platform holds it to the setup work that profile needs. The oracle is the matrix the review states,
restated here: every setup area is mandatory for both manufacturing profiles, and a services and trading company is only
shown its stock position (optional: a warning, never a blocker). Two things follow and are checked through the public API:
a company with no stock loaded cannot go live as a manufacturer but may as a services company, and a services company is
not required to have a place that holds stock. Changing the profile is a control change: one administrator proposes, a
different one approves, a reason is required, and one change waits at a time. Nothing here reads the implementation.
"""

import uuid

import env
import lib
from block1 import Checker, js
from fastapi.testclient import TestClient
from lib import Outcome
from p2p.main import app
from p2p.masters.importer import import_masters
from p2p.platform import routing, tenants, users
from p2p.platform.tokens import create_access_token
from sqlalchemy import text
from sqlalchemy.orm import Session

ID = "E214"
TITLE = "A company is held to the setup work its operating profile needs, and changes it only by maker-checker"
REQUIREMENT = (
    "Review §2.2 row 7 (small companies are not overwhelmed: an operating profile and a mandatory/optional/hidden "
    "matrix), §10 WP2 2.1 and 2.2; D-22 (a control change is proposed by one administrator and approved by another)"
)
PASSWORD = "correct horse battery"
PROFILES = ("manufacturing_erp", "manufacturing_standalone", "services_trading")
# the matrix the review states, written from the profile's own description (not from the code)
MANDATORY = "mandatory"
OPTIONAL = "optional"
ORACLE = {
    "manufacturing_erp": {area: MANDATORY for area in (
        "masters", "admins", "approval_bands", "approvers", "non_po_rules", "separation", "duties", "pending_changes",
        "company_bank", "supplier_bank", "payment_payers", "holidays", "close_ready", "cutover_import", "stock_position")},
    "manufacturing_standalone": {},  # the same as the ERP one
    "services_trading": {area: MANDATORY for area in (
        "masters", "admins", "approval_bands", "approvers", "non_po_rules", "separation", "duties", "pending_changes",
        "company_bank", "supplier_bank", "payment_payers", "holidays", "close_ready", "cutover_import")} | {"stock_position": OPTIONAL},
}  # fmt: skip
ORACLE["manufacturing_standalone"] = dict(ORACLE["manufacturing_erp"])
ADDED_AREAS = ("non_po_rules", "payment_payers", "close_ready")
NO_STOCK = "no opening stock and no stock history loaded"
NO_STORE = "no location holds stock"


def run(ctx: lib.Ctx) -> Outcome:
    env.forget_tenants("e214")
    try:
        return _run(ctx)
    finally:
        env.forget_tenants("e214")


def _company() -> tuple[str, dict[str, dict[str, str]], Session]:
    """A company with its master data and no stock history at all, and two administrators of its own."""
    slug = env.slug("e214")
    assert tenants.create_tenant(slug, load_reference=False).ok
    db = Session(routing.engine_for(slug))
    assert import_masters(db, lib.DATASET).rejected == []
    db.execute(text("delete from stock_opening"))  # nothing on the shelves yet
    db.commit()
    heads = {}
    for who in ("admin", "admin2"):
        uid = users.create_user(slug, f"{who}.{uuid.uuid4().hex[:6]}@eval.example", PASSWORD, who, "Admin")
        heads[who] = {"Authorization": f"Bearer {create_access_token(uid, slug, 'Admin')}"}
    return slug, heads, db


def _run(ctx: lib.Ctx) -> Outcome:
    out = Outcome(True)
    check = Checker(out)
    lib.capture_mail()
    client = TestClient(app)
    slug, heads, db = _company()

    def readiness(group: str = "all") -> dict:
        r = client.get("/api/company/readiness", params={"group": group}, headers=heads["admin"])
        return js(r) if r.status_code == 200 else {"_status": r.status_code}

    def checklist(group: str = "all") -> dict:
        r = client.get("/api/setup/checklist", params={"group": group}, headers=heads["admin"])
        return js(r) if r.status_code == 200 else {"_status": r.status_code}

    def check_of(report: dict, code: str) -> dict:
        return next((c for c in report.get("checks", []) if c.get("code") == code), {})

    def area_of(report: dict, code: str) -> dict:
        return next((a for a in report.get("areas", []) if a.get("code") == code), {})

    def propose(profile: str, reason: str = "eval: the profile changes") -> object:
        return client.put(
            "/api/setup/operating-profile",
            json={"profile": profile, "reason": reason},
            headers=heads["admin"],
        )

    # 1. the three profiles and the matrix, as the review states it
    named = client.get("/api/setup/profiles", headers=heads["admin"])
    check(named.status_code == 200, f"the profiles answered {named.status_code}")
    found = js(named) if named.status_code == 200 else {}
    check(
        {p["code"] for p in found.get("profiles", [])} == set(PROFILES),
        f"the profiles offered are {[p.get('code') for p in found.get('profiles', [])]}",
    )
    check(
        found.get("profile", {}).get("code") in PROFILES,
        f"the company's profile is {found.get('profile')}",
    )
    default = found.get("profile", {}).get("code")
    check(
        default == "manufacturing_standalone",
        f"a company that has not chosen is {default}, not a manufacturer",
        "low",
    )
    started = {area["code"]: area["applicability"] for area in found.get("areas", [])}
    check(
        started == ORACLE[default],
        f"the matrix for {default} is {started}, the review's is {ORACLE[default]}",
    )
    check(len(started) == 15, f"the setup matrix has {len(started)} areas, C5 has 15")
    for area in ADDED_AREAS:
        check(started.get(area) == MANDATORY, f"the setup matrix does not require {area}: {started.get(area)}")
    out.metrics["the matrix"] = f"{len(started)} areas, {sum(1 for v in started.values() if v == MANDATORY)} mandatory"

    # 2. no stock: a manufacturer's stock position blocks, and a services company's does not
    before = readiness()
    for area in ADDED_AREAS:
        check(check_of(before, area).get("code") == area, f"readiness has no {area} check")
    stock = check_of(before, "stock_position")
    check(
        stock.get("severity") == "blocker" and stock.get("ok") is False,
        f"stock_position is {stock}",
    )
    check(
        NO_STOCK in (stock.get("problems") or []),
        f"stock_position does not say why: {stock.get('problems')}",
    )
    blocked = [c["code"] for c in before.get("checks", []) if not c.get("ok") and c.get("severity") == "blocker"]
    check(
        "stock_position" in blocked,
        f"a manufacturing company with no stock is not blocked: {blocked}",
    )

    # 3. changing the profile: a reason, one at a time, by another administrator
    check(
        propose("services_trading", " ").status_code == 422,
        "a profile change with no reason was accepted",
    )
    check(propose("food_service").status_code == 422, "an unknown profile was accepted")
    check(
        propose("services_trading").status_code == 202,
        "the profile change was not taken as a proposal",
    )
    waiting = propose("manufacturing_erp")
    check(
        waiting.status_code == 409,
        f"a second change while one waits answered {waiting.status_code}",
    )
    proposals = client.get("/api/setup/pending", headers=heads["admin2"]).json()
    mine = [p for p in proposals if p.get("area") == "company" and p.get("key") == "operating_profile"]
    check(len(mine) == 1, f"the waiting change is not listed once: {proposals}")
    if mine:
        pid = int(mine[0]["proposal_id"])
        refused = client.post(f"/api/admin/proposals/{pid}/approve", json={}, headers=heads["admin"])
        check(
            refused.status_code == 403,
            f"the proposer approved their own change ({refused.status_code})",
        )
        done = client.post(f"/api/admin/proposals/{pid}/approve", json={}, headers=heads["admin2"])
        check(
            done.status_code == 200 and js(done).get("execution") == "ok",
            f"the change was not applied: {done.text[:200]}",
        )
    after = readiness()
    check(
        after.get("profile") == "services_trading",
        f"readiness reports the profile {after.get('profile')}",
    )
    stock = check_of(after, "stock_position")
    check(
        stock.get("severity") == "warning" and stock.get("ok") is False,
        f"a services company's stock is {stock}",
    )
    blocked = [c["code"] for c in after.get("checks", []) if not c.get("ok") and c.get("severity") == "blocker"]
    check(
        "stock_position" not in blocked,
        f"a services company is still blocked by its stock: {blocked}",
    )
    shown = area_of(checklist(), "stock_position")
    check(
        shown.get("applicability") == OPTIONAL and not shown.get("blocked"),
        f"the checklist shows {shown}",
    )
    out.metrics["services_trading"] = f"stock_position {stock.get('severity')}, blockers {blocked}"

    # 4. a place that holds stock: a manufacturer must have one, a services company need not
    db.execute(text("update location set is_stock_location = false"))
    db.commit()
    services = [
        p for c in readiness("setup").get("checks", []) if c.get("code") == "masters" for p in c.get("problems") or []
    ]
    check(
        NO_STORE not in services,
        f"a services company is still asked for a store: {services}",
    )
    # back to a manufacturer (two administrators, the same way), and it is
    asked = propose("manufacturing_standalone")
    check(
        asked.status_code == 202,
        f"the second profile change answered {asked.status_code}",
    )
    if asked.status_code == 202:
        pid = int(asked.json()["proposal_id"])
        client.post(f"/api/admin/proposals/{pid}/approve", json={}, headers=heads["admin2"])
    manufacturing = [
        p for c in readiness("setup").get("checks", []) if c.get("code") == "masters" for p in c.get("problems") or []
    ]
    check(
        NO_STORE in manufacturing,
        f"a manufacturer may go live with no store: {manufacturing}",
    )
    db.execute(text("update location set is_stock_location = true"))
    db.commit()

    # 5. reading is not audited, and only the setup people read it
    read_before = int(db.execute(text("select count(*) from audit_event")).scalar_one())
    readiness("setup")
    checklist("setup")
    check(
        int(db.execute(text("select count(*) from audit_event")).scalar_one()) == read_before,
        "reading the checklist wrote audit rows",
    )
    store_email = f"store.{uuid.uuid4().hex[:6]}@eval.example"
    store = users.create_user(slug, store_email, PASSWORD, "Store keeper", "Store")
    as_store = {"Authorization": f"Bearer {create_access_token(store, slug, 'Store')}"}
    check(
        client.get("/api/setup/checklist", headers=as_store).status_code == 403,
        "the store read the checklist",
    )
    check(
        client.get("/api/setup/checklist", params={"group": "nope"}, headers=heads["admin"]).status_code == 422,
        "an unknown group is not 422",
    )
    check(
        client.get("/api/setup/profiles", headers=as_store).status_code == 403,
        "the store read the matrix",
    )

    # 6. the change is in the setup history with who proposed and who approved it
    history = (
        db.execute(
            text(
                "select area, key, reason, old_value, new_value, approved_by from setup_change where key = 'operating_profile' order by id"
            )
        )
        .mappings()
        .all()
    )
    check(
        len(history) == 2,
        f"the setup history holds {len(history)} profile changes, not two",
    )
    if len(history) == 2:
        first, second = history[0], history[1]
        check((first["area"], first["key"], first["reason"]) == ("company", "operating_profile", "eval: the profile changes"),
              f"the history row is {dict(first)}")  # fmt: skip
        check(first["new_value"] == "services_trading" and second["new_value"] == "manufacturing_standalone",
              f"the history values are {[h['new_value'] for h in history]}")  # fmt: skip
        check(first["approved_by"] is not None and second["approved_by"] is not None,
              "a profile change was applied without an approver")  # fmt: skip

    db.close()
    return out
