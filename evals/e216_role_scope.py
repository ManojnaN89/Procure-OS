"""E216: a role limited to one place works there and nowhere else, at the business action (WP3), from review §2.4 row 1.

The review found that role scope exists (`user_role.scope_location`/`scope_department`, honoured by approvals) but is
enforced only where a caller passes the place - every other screen used `can_anywhere`. The oracle here is the permission
and the place, not the code: a store role limited to Chakan issues stock and corrects a count at Chakan (200) and is
refused at Sanand (403), while a storekeeper with no limit is refused at Sanand only because Sanand holds no stock (409,
not 403). A requester limited to Chakan raises a request for Chakan (200) and is refused one for Sanand (403). Reading is
never refused: the screen still opens.
"""

import uuid

import env
import lib
from block0d import Company, failed, on_hand_oracle
from block1 import Checker, js
from lib import Outcome
from sqlalchemy import text

from p2p.platform import users

ID = "E216"
TITLE = (
    "A role limited to one place cannot act at another: stock issue, a stock count and a new request are refused there"
)
REQUIREMENT = (
    "Review §2.4 row 1 (role-based, configurable, scoped by organisation: the gap is enforcement at every business "
    "action, not the data model) and §10 WP3 3.1; D-9 (multiple roles, scope by place and department)"
)
PASSWORD = "correct horse battery"
CHAKAN, SANAND = "PLT-CKN", "PLT-SND"


def run(ctx: lib.Ctx) -> Outcome:
    env.forget_tenants("e216")
    try:
        return _run(ctx)
    finally:
        env.forget_tenants("e216")


def _run(ctx: lib.Ctx) -> Outcome:
    out = Outcome(True)
    check = Checker(out)
    lib.capture_mail()
    co = Company.make("e216", "apex")
    # an item with stock on the shelf at Chakan, replayed from the dataset (never from the platform's own figures)
    on_hand = on_hand_oracle(co.dataset)
    item = next(i for (i, place), qty in sorted(on_hand.items()) if place == CHAKAN and qty >= 5)
    before = failed(co.readiness("setup"))
    # a login of its own, linked to a person of the organisation, whose store and requester roles cover Chakan only
    name = f"scoped{uuid.uuid4().hex[:5]}"
    email = co.email(name)
    uid = users.create_user(co.slug, email, PASSWORD, "Scoped at Chakan", "AP")
    users.grant_role(co.slug, uid, "Store", location=CHAKAN)
    users.grant_role(co.slug, uid, "Requester", location=CHAKAN)
    # Apex has five people: the login's person (U11) is one more of the organisation, at Chakan like Operations
    co.db.execute(
        text(
            "insert into org_user (code, employee_no, name, designation, email, phone, department_code, location_code, "
            "manager_code, approval_limit, notify_by, active) select 'U11', 'EMP0011', 'Scoped at Chakan', designation, "
            ":e, '+91 00000 00011', department_code, location_code, manager_code, 0, notify_by, true "
            "from org_user where code = 'U01'"
        ),
        {"e": email},
    )
    co.db.commit()
    co.people[name] = {"code": "U11", "name": "Scoped at Chakan"}

    def issue(who: str, place: str) -> object:
        return co.call(
            who,
            "POST",
            "/api/inventory/issue",
            {"item_code": item, "location": place, "qty": "1"},
        )

    def count(who: str, place: str) -> object:
        return co.call(
            who,
            "POST",
            "/api/inventory/count",
            {
                "item_code": item,
                "location": place,
                "counted_qty": "1",
                "reason": "eval scope",
            },
        )

    def ask(who: str, place: str) -> object:
        return co.call(
            who,
            "POST",
            "/api/requisitions",
            {
                "lines": [{"item_code": item, "qty": "2"}],
                "need_by": "2026-11-20",
                "location": place,
                "reason": "eval scope",
            },
        )

    store = (co.holders("store") or co.holders("operations"))[0]  # Apex: Operations keeps the store
    # the baseline: Sanand is not a store, so even a storekeeper with no limit is refused there - for the place, not the role
    here = issue(store, CHAKAN)
    check(
        here.status_code == 200,
        f"the storekeeper could not issue at {CHAKAN}: {here.status_code} {here.text[:160]}",
    )
    there = issue(store, SANAND)
    check(
        there.status_code != 403,
        f"a storekeeper with no limit is refused by role at {SANAND}: {there.text[:160]}",
    )

    # the scoped login: refused at Sanand by its role, allowed at Chakan
    refused = issue(name, SANAND)
    check(
        refused.status_code == 403,
        f"a role limited to {CHAKAN} issued at {SANAND}: {refused.status_code}",
    )
    check(
        SANAND in str(refused.text),
        f"the refusal does not name the place: {refused.text[:160]}",
    )
    allowed = issue(name, CHAKAN)
    check(
        allowed.status_code == 200,
        f"the scoped store could not issue at {CHAKAN}: {allowed.text[:160]}",
    )

    refused = count(name, SANAND)
    check(
        refused.status_code == 403,
        f"a role limited to {CHAKAN} corrected a count at {SANAND}: {refused.status_code}",
    )
    allowed = count(name, CHAKAN)
    check(
        allowed.status_code == 200,
        f"the scoped store could not correct a count at {CHAKAN}: {allowed.text[:160]}",
    )

    refused = ask(name, SANAND)
    check(
        refused.status_code == 403,
        f"a requester limited to {CHAKAN} raised a request for {SANAND}: {refused.status_code}",
    )
    allowed = ask(name, CHAKAN)
    check(
        allowed.status_code == 200,
        f"the scoped requester could not raise a request for {CHAKAN}: {allowed.text[:160]}",
    )
    made = str(js(allowed).get("id") or "") if allowed.status_code == 200 else ""
    if made:
        check(
            co.one("select ship_to_location from request where no = :n", n=made) == CHAKAN,
            "the request was not raised for the place asked",
        )

    # reading is never refused for a scope: the screen still opens
    seen = co.call(name, "GET", "/api/inventory")
    check(
        seen.status_code == 200,
        f"the scoped store could not read the inventory: {seen.status_code}",
    )
    check(
        co.call(store, "GET", "/api/inventory").status_code == 200,
        "the storekeeper could not read the inventory",
    )

    # nothing moved at the place the role does not reach
    moved = co.one(
        "select count(*) from stock_movement where location_code = :l and source = 'platform'",
        l=SANAND,
    )
    check(int(moved or 0) == 0, f"{moved} stock movements were written at {SANAND}")

    # the readiness of the company is untouched by any of this
    after = failed(co.readiness("setup"))
    check(
        after == before,
        f"the scope changes moved setup readiness: {sorted(before)} to {sorted(after)}",
    )
    out.metrics["refusals"] = "issue, count and request at PLT-SND: 403; at PLT-CKN: 200"
    co.drop()
    return out
